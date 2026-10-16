import type { DictionaryUnitRow, DictionaryAliasConflict } from "./api";
import { formatBeijingTime } from "./utils/datetime";

export const dictionaryListQueryPolicy = {
  staleTime: 30_000,
  refetchOnWindowFocus: false,
  retry: false,
} as const;

export function splitAliases(value: string): string[] {
  return [...new Set(value.split(/[\n,，、;/；|]/).map(alias => alias.trim()).filter(Boolean))];
}

export interface DictionaryBuildingCard {
  building: string;
  rows: DictionaryUnitRow[];
  units: Array<{ value: string; rawCount: number; rows: DictionaryUnitRow[] }>;
  unitCount: number;
  rawCount: number;
  duplicateCount: number;
}

/** Group only the rows of one stable estate; never infer a building relationship. */
export function buildingCards(rows: DictionaryUnitRow[]): DictionaryBuildingCard[] {
  const groups = new Map<string, DictionaryBuildingCard>();
  const unitGroups = new Map<string, Map<string, DictionaryBuildingCard["units"][number]>>();
  for (const row of rows) {
    let card = groups.get(row.building);
    if (!card) {
      card = { building: row.building, rows: [], units: [], unitCount: 0, rawCount: 0, duplicateCount: 0 };
      groups.set(row.building, card);
      unitGroups.set(row.building, new Map());
    }
    const value = row.unit === null || row.unit === undefined ? "" : String(row.unit);
    const rawCount = Number.isFinite(row.rawCount) ? Math.max(0, row.rawCount) : 1;
    const units = unitGroups.get(row.building)!;
    let unit = units.get(value);
    if (!unit) {
      unit = { value, rawCount: 0, rows: [] }; card.units.push(unit);
      units.set(value, unit);
      if (value !== "") card.unitCount += 1;
    }
    unit.rows.push(row); unit.rawCount += rawCount;
    card.rows.push(row); card.rawCount += rawCount;
    card.duplicateCount += Math.max(0, rawCount - 1);
  }
  return [...groups.values()];
}

export function filterBuildingCards(cards: DictionaryBuildingCard[], query: string): DictionaryBuildingCard[] {
  const needle = query.trim().toLocaleLowerCase();
  return needle ? cards.filter(card => card.building.toLocaleLowerCase().includes(needle)) : cards;
}

export function unitText(value: string | number | null | undefined): string {
  return value === null || value === undefined || value === "" ? "未提供" : String(value);
}

export function aliasConflictKeys(conflicts: DictionaryAliasConflict[]): string[] {
  return [...new Set(conflicts.map(conflict => conflict.key || conflict.id).filter((key): key is string => !!key))];
}

export function detailText(value: unknown): string {
  if (value === null || value === undefined || value === "") return "未提供";
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(detailText).join("、") || "（空）";
  return typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
}

export function actorName(actor: unknown): string {
  if (typeof actor === "string") return actor;
  if (actor && typeof actor === "object") {
    const user = actor as { name?: string; username?: string };
    return user.name || user.username || "系统";
  }
  return "系统";
}

export function dictionaryTime(value: string | number | null | undefined): string {
  if (typeof value === "number") {
    const date = new Date(value < 1e12 ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? "—" : formatBeijingTime(date.toISOString());
  }
  return formatBeijingTime(value);
}
