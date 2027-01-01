// DWG worker (2026-11-04). Runs on GitHub Actions (.github/workflows/dwg-convert.yml).
//
// 1. Proves who it is to the dwg-worker function with a GitHub OIDC token (no stored secret).
// 2. Claims queued DWG uploads. For each one it gets a short-lived download link and upload link.
// 3. Reads the DWG with LibreDWG (libredwg-web), draws it as a vector PDF with real text (dwg2pdf.py),
//    uploads the PDF, and reports done. The app then analyses that PDF like any other drawing.
//
// This repository is public, so the log never shows file names, links or drawing content: job ids only.
// LibreDWG is GPL-3.0; it runs here, on our build server, and is never sent to users' browsers.
import { Dwg_File_Type, LibreDwg } from "@mlightcad/libredwg-web";
// 10 Dec 2026: a newer LibreDWG build, tried only when the current one cannot open a file (12 sheets of one
// upload failed with "out of WASM memory" on 0.8.4, even one by one and with small files).
import { Dwg_File_Type as Dwg_File_Type_New, LibreDwg as LibreDwgNew } from "libredwg-new";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { failReason } from "./fail-reason.mjs";

const FN = process.env.DWG_WORKER_URL;            // https://<project>.supabase.co/functions/v1/dwg-worker
// GitHub's OIDC tokens are short-lived, so a fresh one is fetched for every call.
async function oidc() {
  const u = process.env.ACTIONS_ID_TOKEN_REQUEST_URL, t = process.env.ACTIONS_ID_TOKEN_REQUEST_TOKEN;
  if (!u || !t) throw new Error("no OIDC (needs permissions: id-token: write)");
  const r = await fetch(u + "&audience=quantora-dwg", { headers: { authorization: "bearer " + t } });
  const j = await r.json();
  if (!j.value) throw new Error("OIDC token request failed");
  return j.value;
}
const DEADLINE = Date.now() + 22 * 60 * 1000;     // stop claiming after 22 minutes; the job has 35
const HERE = path.dirname(new URL(import.meta.url).pathname);

// A dropped connection (common after a long conversion) is retried, not fatal.
async function call(action, body = {}) {
  let last = "";
  for (let i = 0; i < 4; i++) {
    try {
      const r = await fetch(FN, {
        method: "POST",
        headers: { "content-type": "application/json", "x-github-oidc": await oidc(), connection: "close" },
        body: JSON.stringify({ action, ...body }),
      });
      const j = await r.json().catch(() => ({}));
      if (r.ok) return j;
      last = `${r.status} ${j.error || ""}`;
      if (r.status < 500) break;           // a real refusal: do not hammer
    } catch (e) { last = e.cause?.code || e.message; }
    await new Promise((res) => setTimeout(res, 3000 * (i + 1)));
  }
  throw new Error(`${action} failed: ${last}`);
}

// Keeps only what the renderer reads; a big DWG's full JSON can be hundreds of MB.
const DROP = new Set(["bmpPreview", "xdata", "classes", "satCache", "proxyGraphics", "binaryData", "frozenLayerIds"]);
function toJson(db) {
  const out = { header: { MEASUREMENT: db.header?.MEASUREMENT, INSUNITS: db.header?.INSUNITS },
    tables: { LAYER: db.tables?.LAYER, BLOCK_RECORD: db.tables?.BLOCK_RECORD },
    objects: { LAYOUT: db.objects?.LAYOUT }, entities: db.entities };
  return JSON.stringify(out, (k, v) => (DROP.has(k) ? undefined : typeof v === "bigint" ? Number(v) : v));
}

// A fresh LibreDWG for every file: after a file it cannot read, the same instance can fail on the next one.
// second reader (libdxfrw dwg2dxf), built by the workflow; optional
const SECOND_READER = process.env.DWG2DXF || "";
const LIBS = [
  { name: "0.8.4", create: () => LibreDwg.create(path.join(HERE, "node_modules/@mlightcad/libredwg-web/wasm/")), type: Dwg_File_Type.DWG },
  { name: "0.9.11", create: () => LibreDwgNew.create(path.join(HERE, "node_modules/libredwg-new/wasm/")), type: Dwg_File_Type_New.DWG },
];
async function readDwg(bytes) {
  let first = null;
  for (const L of LIBS) {
    try {
      const lib = await L.create();
      const dwg = lib.dwg_read_data(bytes, L.type);
      if (!dwg) throw new Error("This DWG could not be opened (it may be damaged, password-protected or a very new version).");
      const db = lib.convert(dwg);
      try { lib.dwg_free(dwg); } catch (_) {}
      if (!db?.entities?.length) throw new Error("The DWG opened but has no drawing content.");
      return { db, reader: L.name };
    } catch (e) { if (!first) first = e; }
  }
  throw first;
}

// A big DWG (over 6 MB) can need 6+ GB while it converts, so it runs alone: it waits for the other lanes to
// finish their file, and no other file starts until it is done. Small files run side by side.
const HEAVY_BYTES = 6 * 1024 * 1024;
const gate = { active: 0, heavy: false, waiters: [] };
function gateWake() { const w = gate.waiters.splice(0); w.forEach((f) => f()); }
async function gateEnter(heavy) {
  for (;;) {
    if (heavy ? (gate.active === 0) : !gate.heavy) { gate.active++; if (heavy) gate.heavy = true; return; }
    await new Promise((r) => gate.waiters.push(r));
  }
}
function gateLeave(heavy) { gate.active--; if (heavy) gate.heavy = false; gateWake(); }

// python3 dwg2pdf.py as a child process that does not block the other lanes; same result shape as spawnSync
function runPy(args, timeoutMs) {
  return new Promise((resolve) => {
    const ch = spawn("python3", args, { stdio: ["ignore", "ignore", "pipe"] });
    let stderr = "", killed = false;
    ch.stderr.on("data", (d) => { if (stderr.length < (1 << 20)) stderr += d; });
    const t = setTimeout(() => { killed = true; ch.kill("SIGKILL"); }, timeoutMs);
    ch.on("close", (code) => { clearTimeout(t); resolve({ status: killed ? null : code, stderr }); });
    ch.on("error", (e) => { clearTimeout(t); resolve({ status: 1, stderr: String(e && e.message || e) }); });
  });
}

async function convert(job, dir) {
  const src = path.join(dir, "in.dwg"), js = path.join(dir, "in.json"), pdf = path.join(dir, "out.pdf"), rep = path.join(dir, "report.json");
  const res = await fetch(job.download_url).catch((e) => { throw new Error("download: " + (e.cause?.code || e.message)); });
  if (!res.ok) throw new Error(`download ${res.status}`);
  const bytes = new Uint8Array(await res.arrayBuffer());
  const heavy = bytes.length > HEAVY_BYTES;
  await gateEnter(heavy);
  try { return await convertBytes(job, dir, bytes, src, js, pdf, rep); } finally { gateLeave(heavy); }
}

async function convertBytes(job, dir, bytes, src, js, pdf, rep) {
  const t0 = Date.now();
  let reader;
  try {
    const r0 = await readDwg(bytes);
    reader = r0.reader;
    fs.writeFileSync(js, toJson(r0.db));
  } catch (first) {
    // 1 Jan 2027 (owner): second reader. Some DWGs (e.g. AutoCAD 2007 single line diagrams) open in
    // libredwg with "no drawing content"; libdxfrw reads them. dwg2dxf writes a DXF, dxf2json.py turns it
    // into the same JSON shape, and dwg2pdf.py draws it as before. Used only when libredwg fails.
    if (!SECOND_READER || !fs.existsSync(SECOND_READER)) { console.log(`job ${job.job_id}: second reader not available`); throw first; }
    fs.writeFileSync(src, bytes);
    const dxf = path.join(dir, "in.dxf");
    const a = spawnSync(SECOND_READER, [src, "-v2010", dxf], { encoding: "utf8", maxBuffer: 1 << 20, timeout: 10 * 60 * 1000 });
    console.log(`job ${job.job_id}: second reader exit ${a.status}${a.error ? " " + a.error.code : ""}${fs.existsSync(dxf) ? "" : " (no DXF)"}`);
    if (!fs.existsSync(dxf)) throw first;
    const b = spawnSync("python3", [path.join(HERE, "dxf2json.py"), dxf, js], { encoding: "utf8", maxBuffer: 1 << 20, timeout: 10 * 60 * 1000 });
    console.log(`job ${job.job_id}: dxf2json exit ${b.status} ${(b.stdout || "").trim().slice(-80)} ${(b.stderr || "").trim().split("\n").pop().slice(0, 160)}`);
    if (b.status !== 0 || !fs.existsSync(js)) throw first;
    try { if (!(JSON.parse(b.stdout.trim().split("\n").pop()).entities > 0)) throw first; } catch (_) { throw first; }
    reader = "libdxfrw";
  }
  // 30 Dec 2026: run asynchronously so several files convert side by side (see LANES)
  const r = await runPy([path.join(HERE, "dwg2pdf.py"), js, pdf, rep, path.join(dir, "preview.jpg")], 18 * 60 * 1000);   // 10 Dec 2026: 12 MB plans need more than 10 minutes
  if (r.status !== 0 || !fs.existsSync(pdf)) throw new Error("Drawing the DWG failed" + (r.status === null ? " (took too long)" : failReason(r.stderr)));
  const report = JSON.parse(fs.readFileSync(rep, "utf8"));
  // a kept-alive connection can be closed by the server during a long conversion: retry the upload
  let up = null, lastErr = "";
  for (let i = 0; i < 3 && !(up && up.ok); i++) {
    try { up = await fetch(job.upload_url, { method: "PUT", headers: { "content-type": "application/pdf", "x-upsert": "true", connection: "close" }, body: fs.readFileSync(pdf) }); }
    catch (e) { lastErr = e.cause?.code || e.message; up = null; }
  }
  if (!up) throw new Error("upload: " + lastErr);
  if (!up.ok) throw new Error(`upload ${up.status}`);
  // a small picture of sheet 1, kept with the job so the admin can check the conversion
  let preview = null;
  try { const pv = path.join(dir, "preview.jpg"); if (fs.existsSync(pv)) preview = fs.readFileSync(pv).toString("base64"); } catch (_) {}
  return {
    preview,
    pages: report.pages.length,
    seconds: Math.round((Date.now() - t0) / 1000),
    // sizes and counts only: no layer or layout names leave the database
    report: { pages: report.pages.map((p) => ({ width_mm: p.width_mm, height_mm: p.height_mm, viewports: p.viewports || 0 })),
              drawn: report.drawn, text: report.text, skipped: report.skipped_types, dwg_bytes: bytes.length,
              xref_blocks: report.xref_blocks, xref_inserts: report.xref_inserts, model_entities: report.model_entities,
              viewports: report.viewports || null, reader },
  };
}

// 30 Dec 2026 (owner: "conversion is the biggest issue"): files used to convert one by one, so 21 sheets of
// one upload took 16 minutes. Now LANES files convert side by side (the runner has 4 CPUs); each lane claims
// one job at a time until nothing is left, so a big upload finishes in about a third of the time.
const LANES = Math.max(1, Math.min(4, Number(process.env.DWG_LANES) || 3));
(async () => {
  if (!FN) { console.log("worker not configured"); process.exit(1); }
  let done = 0, failed = 0, stop = false;
  async function lane() {
    while (!stop && Date.now() < DEADLINE) {
      let jobs = [];
      try { ({ jobs } = await call("claim", { limit: 1 })); } catch (e) { console.log("claim failed, stopping this lane"); stop = true; break; }
      if (!jobs?.length) break;
      for (const job of jobs) {
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dwg-"));
        try {
          const out = await convert(job, dir);
          await call("done", { job_id: job.job_id, path: job.upload_path, ...out });
          console.log(`job ${job.job_id}: done, ${out.pages} page(s), ${out.seconds}s`);
          done++;
        } catch (e) {
          const msg = String(e?.message || e).slice(0, 300);
          console.log(`job ${job.job_id}: failed`); if (process.env.DWG_DEBUG) console.log(msg);
          await call("fail", { job_id: job.job_id, error: msg }).catch(() => {});
          failed++;
        } finally {
          fs.rmSync(dir, { recursive: true, force: true });
        }
      }
    }
  }
  await Promise.all(Array.from({ length: LANES }, (_, i) => new Promise((r) => setTimeout(r, i * 1500)).then(lane)));
  console.log(`finished: ${done} converted, ${failed} failed`);
})().catch((e) => { console.log("worker error:", String(e?.message || e).slice(0, 200)); process.exit(1); });
