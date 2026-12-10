// Use Cargo's resolved dependency graph. Do not include local filesystem paths.
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";

const { packages } = JSON.parse(readFileSync(process.argv[2], "utf8"));
for (const dep of packages.filter(p => p.source)) {
  const root = dirname(dep.manifest_path);
  const files = readdirSync(root, { withFileTypes: true })
    .filter(f => f.isFile() && /^(LICENSE|COPYING|NOTICE|COPYRIGHT)/i.test(f.name))
    .map(f => f.name).sort();
  if (!files.length) throw new Error("Missing notices for " + dep.name);
  console.log(dep.name, dep.version, dep.license, dep.repository || "");
  for (const name of files) {
    console.log(name, "\n", readFileSync(join(root, name), "utf8"));
  }
}
