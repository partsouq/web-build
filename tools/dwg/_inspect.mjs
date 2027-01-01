import { Dwg_File_Type, LibreDwg } from "@mlightcad/libredwg-web";
import { Dwg_File_Type as T2, LibreDwg as L2 } from "libredwg-new";
import fs from "node:fs"; import path from "node:path";
const HERE = "/home/claude/web-build/tools/dwg";
const f = process.argv[2];
const bytes = new Uint8Array(fs.readFileSync(f));
for (const [name, C, T, dir] of [["0.8.4", LibreDwg, Dwg_File_Type.DWG, "node_modules/@mlightcad/libredwg-web/wasm/"], ["0.9.11", L2, T2.DWG, "node_modules/libredwg-new/wasm/"]]) {
  try {
    const lib = await C.create(path.join(HERE, dir));
    const dwg = lib.dwg_read_data(bytes, T);
    const db = lib.convert(dwg);
    const br = db.tables?.BLOCK_RECORD?.entries || [];
    const ents = br.reduce((n,b)=>n+(b.entities?.length||0),0);
    console.log(name, "entities", db.entities?.length, "blocks", br.length, "block ents", ents, "layouts", (db.objects?.LAYOUT||[]).length,
      JSON.stringify((db.objects?.LAYOUT||[]).map(l=>l.layoutName||l.name)).slice(0,200));
    const big = br.map(b=>[b.name, b.entities?.length||0]).sort((a,b)=>b[1]-a[1]).slice(0,8);
    console.log("  top blocks", JSON.stringify(big));
  } catch (e) { console.log(name, "ERR", e.message); }
}
