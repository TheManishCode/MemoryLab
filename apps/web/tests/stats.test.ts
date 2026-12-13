import { describe, expect, it } from "vitest";
import { groupByModel, median } from "@/lib/stats";
import type { LeaderRow } from "@/lib/types";

const row = (model_id: string | null, progress_score: number, id = `run-${model_id}-${progress_score}`): LeaderRow => ({
  id,
  model_id,
  provider: model_id === null ? null : "fake",
  progress_score,
  steps: 10,
  tokens_in: 100,
  tokens_out: 20,
});

describe("median", () => {
  it("takes the middle of an odd count and the mean of the middle pair for an even one", () => {
    expect(median([5])).toBe(5);
    expect(median([3, 1, 2])).toBe(2);
    expect(median([1, 2, 3, 4])).toBe(2.5);
  });

  it("sorts before taking the middle and does not touch the caller's array", () => {
    const values = [9, 1, 5, 3];
    expect(median(values)).toBe(4);
    expect(values).toEqual([9, 1, 5, 3]);
  });

  it("has no median for no values", () => {
    expect(median([])).toBeNull();
  });
});

describe("groupByModel", () => {
  it("reports median, range and n per model, never a bare mean", () => {
    const groups = groupByModel([row("a", 1), row("a", 5), row("a", 3), row("b", 2)]);
    expect(groups).toEqual([
      { model: "a", n: 3, median: 3, min: 1, max: 5 },
      { model: "b", n: 1, median: 2, min: 2, max: 2 },
    ]);
  });

  it("puts runs with no model in one named group instead of dropping them", () => {
    const groups = groupByModel([row(null, 4), row(null, 2)]);
    expect(groups).toEqual([{ model: "unknown model", n: 2, median: 3, min: 2, max: 4 }]);
  });

  it("orders by median and breaks a tie with the larger n", () => {
    const groups = groupByModel([row("small", 3), row("big", 3), row("big", 3), row("low", 1)]);
    expect(groups.map((g) => [g.model, g.n])).toEqual([["big", 2], ["small", 1], ["low", 1]]);
  });

  it("returns nothing for no runs", () => {
    expect(groupByModel([])).toEqual([]);
  });
});
