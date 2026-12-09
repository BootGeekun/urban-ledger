import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const publisher = fileURLToPath(new URL("../scripts/publish_retail_rent.py", import.meta.url));
const header = "month,area,area_code,item_code,unit,value,source_url,status,source_marker,source_file";
const source = "https://www.e-stat.go.jp/dbview?sid=0003421913";

test("rent publication preserves revisions, excludes missing prices and keeps the last valid release", (t) => {
  const dir = mkdtempSync(path.join(tmpdir(), "machi-rent-test-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "fixture.csv");
  const target = path.join(dir, "public");
  const pointer = () => JSON.parse(readFileSync(path.join(target, "current.json"), "utf8"));
  const payload = (manifest) => JSON.parse(readFileSync(path.join(target, manifest.areas["27140"]), "utf8"));
  function observation(month, value) {
    const status = value === null ? "unavailable,***" : "published,";
    return [month, "堺市", "27140", "3001", "円/月・3.3㎡", value ?? "", source, status, "fixture"].join(",");
  }
  function run(rows) {
    writeFileSync(file, [header, ...rows, ""].join("\n"));
    return spawnSync("python3", [publisher, file, target], { encoding: "utf8" });
  }
  const march = observation("2024-03", 5110);
  const first = [observation("2024-01", 5100), observation("2024-02", null), march];
  assert.equal(run(first).status, 0);
  const original = pointer();
  assert.deepEqual(payload(original).values, [5100, 5110]);
  assert.deepEqual(payload(original).unavailableMonths, ["2024-02"]);
  assert.deepEqual(payload(original).changes.map((change) => change.month), ["2024-01"]);

  assert.equal(run(first).status, 0);
  assert.deepEqual(pointer(), original);
  assert.equal(readdirSync(path.join(target, "versions")).length, 1);

  const revised = [observation("2024-01", 5102), first[1], march, observation("2024-04", 5130)];
  assert.equal(run(revised).status, 0);
  const current = pointer();
  assert.notEqual(current.version, original.version);
  assert.equal(current.through, "2024-04");
  assert.deepEqual(payload(current).values, [5102, 5110, 5130]);
  assert.deepEqual(payload(original).values, [5100, 5110]);

  assert.notEqual(run([...revised, march]).status, 0);
  assert.deepEqual(pointer(), current);
  assert.equal(readdirSync(path.join(target, "versions")).length, 2);
});
