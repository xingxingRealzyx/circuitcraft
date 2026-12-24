// Use PCBcraft's own OCCT build and registered STEP frame for the package envelope.
const {resolve} = require("node:path");
const fs = require("node:fs");
const init = require(require.resolve("occt-import-js", {paths: [resolve(process.argv[2])]}));
async function run() {
    const occt = await init();
    const parts = JSON.parse(fs.readFileSync(0, "utf8"));
    const out = {};
    for (const [id,part] of Object.entries(parts)) {
        const mesh = occt.ReadStepFile(Buffer.from(part.step), {
            linearUnit: "millimeter", linearDeflectionType: "absolute_value",
            linearDeflection: 0.012, angularDeflection: 0.35
        });
        if (!mesh.success || !mesh.meshes.length) throw Error(id + " STEP import");
        if (part.body.rotation_xyz.some(v => v !== 0)) throw Error(id + " non-axis-aligned STEP");
        const lo = [Infinity,Infinity,Infinity], hi = [-Infinity,-Infinity,-Infinity];
        for (const m of mesh.meshes) {
            const pts = m.attributes.position.array;
            for (let i=0;i<pts.length;i++) {
                const t=i%3, v=pts[i]+part.body.translation_xyz[t];
                lo[t]=Math.min(lo[t],v);
                hi[t]=Math.max(hi[t],v);
            }
        }
        out[id]=[lo,hi].map(row=>row.map(n=>Number(n.toFixed(5))));
    }
    process.stdout.write(JSON.stringify(out));
}
run().catch(e => {console.error(e); process.exitCode=1;});
