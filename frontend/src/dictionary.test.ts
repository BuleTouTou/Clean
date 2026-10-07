import { describe, expect, test } from "bun:test";
import { aliasConflictKeys, buildingCards, filterBuildingCards, splitAliases, unitText } from "./dictionary";

describe("dictionary display and alias drafts", () => {
  test("keeps literal zero, unknown unit and a missing building distinct", () => {
    expect(unitText("0")).toBe("0");
    expect(unitText(0)).toBe("0");
    expect(unitText("")).toBe("未提供");
    expect(buildingCards([])).toEqual([]);
  });
  test("parses all supported separators without rewriting alias identity", () => {
    expect(splitAliases(" 甲，乙、甲;丙；丁/戊|己\n G区 ")).toEqual(["甲", "乙", "丙", "丁", "戊", "己", "G区"]);
    expect(splitAliases("A区,a区")).toEqual(["A区", "a区"]);
    expect(splitAliases("\n ")).toEqual([]);
  });
  test("only acknowledges conflict identities returned by the server", () => {
    expect(aliasConflictKeys([{ key: "a" }, { id: "b" }, { key: "a" }, { message: "未知" }])).toEqual(["a", "b"]);
  });
  test("keeps every unit with its exact building, retaining raw rows and duplicates", () => {
    const rows = [
      { building: "1号楼", unit: 0, rawCount: 2, sourceFields: { 单元: 0 } },
      { building: "2号楼", unit: "东单元", rawCount: 1, sourceFields: { 单元: "东单元" } },
      { building: "1号楼", unit: "", rawCount: 1, sourceFields: { 单元: "" } },
      { building: "1号楼", unit: "0", rawCount: 1, sourceFields: { 单元: "0", 其他: "另一来源行" } },
      { building: "1栋", unit: "西单元", rawCount: 1, sourceFields: { 单元: "西单元" } },
    ];
    const cards = buildingCards(rows);
    expect(cards.map(card => card.building)).toEqual(["1号楼", "2号楼", "1栋"]);
    expect(cards[0].units.map(unit => unit.value)).toEqual(["0", ""]);
    expect(cards[0].unitCount).toBe(1);
    expect(cards[0].rawCount).toBe(4);
    expect(cards[0].duplicateCount).toBe(1);
    expect(cards[0].units[0].rawCount).toBe(3);
    expect(cards[0].units[0].rows).toEqual([rows[0], rows[3]]);
    expect(cards[1].units.map(unit => unit.value)).toEqual(["东单元"]);
    expect(cards[2].units.map(unit => unit.value)).toEqual(["西单元"]);
    expect(filterBuildingCards(cards, " 2号 ")).toEqual([cards[1]]);
    expect(filterBuildingCards(cards, "不存在")).toEqual([]);
    expect(filterBuildingCards(cards, "")).toEqual(cards);
  });
});
