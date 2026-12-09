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

function observation(month, value, area = "堺市", code = "27140") {
  const status = value === null ? "unavailable,***" : "published,";
  return [month, area, code, "3001", "円/月・3.3㎡", value ?? "", source, status, "fixture"].join(",");
}

test("rent publication preserves revisions, excludes missing prices and keeps the last valid release", (t) => {
  const dir = mkdtempSync(path.join(tmpdir(), "machi-rent-test-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "fixture.csv");
  const target = path.join(dir, "public");
  const pointer = () => JSON.parse(readFileSync(path.join(target, "current.json"), "utf8"));
  const payload = (manifest) => JSON.parse(readFileSync(path.join(target, manifest.areas["27140"]), "utf8"));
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

test("city survey district rotations retain official factors and unadjusted source values", (t) => {
  const dir = mkdtempSync(path.join(tmpdir(), "machi-rent-rotations-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "fixture.csv");
  const target = path.join(dir, "public");
  // December/January values and unavailability as observed in the retained e-Stat table.
  const cities = [
    ["04202", "石巻市", "2009-01", "1.0461", null, 3388],
    ["12227", "浦安市", "2010-01", "1.0090", null, 6968],
    ["15100", "新潟市", "2010-01", "0.9793", 4298, 4205],
    ["22100", "静岡市", "2010-01", "1.0343", 4548, 4701],
    ["22130", "浜松市", "2010-01", "0.9897", 4276, 4222],
    ["33100", "岡山市", "2010-01", "1.0775", 3854, 4137],
    ["38202", "今治市", "2010-01", "0.9823", null, 2909],
  ];
  const previousMonth = (month) => `${Number(month.slice(0, 4)) - 1}-12`;
  const rows = cities.flatMap(([code, name, month, , previous, current]) => [
    observation(previousMonth(month), previous, name, code),
    observation(month, current, name, code),
  ]);
  writeFileSync(file, [header, ...rows, observation("2010-01", 4480), observation("2010-02", 4484), ""].join("\n"));
  const result = spawnSync("python3", [publisher, file, target], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  const manifest = JSON.parse(readFileSync(path.join(target, "current.json"), "utf8"));
  const payload = (code) => JSON.parse(readFileSync(path.join(target, manifest.areas[code]), "utf8"));

  for (const [code, , month, linkFactor, previous, current] of cities) {
    const area = payload(code);
    assert.deepEqual(area.months, previous === null ? [month] : [previousMonth(month), month], code);
    assert.deepEqual(area.values, previous === null ? [current] : [previous, current], code);
    assert.deepEqual(area.changes, [{
      month, scope: "city", linkFactor, hasPreChangeObservations: previous !== null,
      source: `https://www.stat.go.jp/data/kouri/doukou/${month.slice(0, 4)}np/pdf/6koutai.pdf`,
    }], code);
  }
  assert.deepEqual(payload("27140").changes, []);
  assert.deepEqual(payload("27140").values, [4480, 4484]);
});
