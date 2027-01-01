import { Dwg_File_Type, LibreDwg } from "@mlightcad/libredwg-web";
import { Dwg_File_Type as T2, LibreDwg as L2 } from "libredwg-new";
import fs from "node:fs"; import path from "node:path";
const HERE = "/home/claude/web-build/tools/dwg";
const [src, out] = process.argv.slice(2);
const bytes = new Uint8Array(fs.readFileSync(src));
const LIBS = [[LibreDwg, Dwg_File_Type.DWG, "node_modules/@mlightcad/libredwg-web/wasm/"], [L2, T2.DWG, "node_modules/libredwg-new/wasm/"]];
for (const [C, T, dir] of LIBS) {
  try {
    const lib = await C.create(path.join(HERE, dir));
    const dwg = lib.dwg_read_data(bytes, T); const db = lib.convert(dwg);
    if (!db?.entities?.length) throw new Error("empty");
    const o = { tables: { BLOCK_RECORD: db.tables?.BLOCK_RECORD, LAYER: db.tables?.LAYER }, entities: db.entities };
    fs.writeFileSync(out, JSON.stringify(o, (k, v) => typeof v === "bigint" ? Number(v) : v));
    console.log("ok", src); process.exit(0);
  } catch (e) {}
}
console.log("FAIL", src); process.exit(1);
