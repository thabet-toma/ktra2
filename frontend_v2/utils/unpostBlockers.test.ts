import assert from "node:assert/strict";
import test from "node:test";

import { extractUnpostBlockers } from "./unpostBlockers.ts";

const errorWithData = (data: unknown): Error & { data?: unknown } => {
  const err = new Error("blocked") as Error & { data?: unknown };
  err.data = data;
  return err;
};

test("extractUnpostBlockers: three valid blocker types map to their entity paths", () => {
  const links = extractUnpostBlockers(errorWithData({
    error: "ممنوع",
    blockers: [
      { type: "SUPPLIER_PAYMENT", id: 12, label: "سند #12" },
      { type: "GOODS_RETURN", id: 5, label: "GRR-0005" },
      { type: "PURCHASE_INVOICE", id: 7, label: "PRET-0007" },
    ],
  }));
  assert.deepEqual(links, [
    { label: "سند #12", path: "/supplier-payments?payment_id=12" },
    { label: "GRR-0005", path: "/goods-returns/5" },
    { label: "PRET-0007", path: "/purchase-invoices/7" },
  ]);
});

test("extractUnpostBlockers: LEGACY_PURCHASE_PAYMENT has no path", () => {
  const links = extractUnpostBlockers(errorWithData({
    blockers: [{ type: "LEGACY_PURCHASE_PAYMENT", id: 3, label: "دفعة #3" }],
  }));
  assert.deepEqual(links, [{ label: "دفعة #3", path: null }]);
});

test("extractUnpostBlockers: malformed items are skipped, valid ones kept", () => {
  const links = extractUnpostBlockers(errorWithData({
    blockers: [
      { type: 12, id: 1, label: "x" },
      { type: "SUPPLIER_PAYMENT", id: "12", label: "سند" },
      { type: "SUPPLIER_PAYMENT", id: 1.5, label: "سند" },
      { type: "SUPPLIER_PAYMENT", id: 12, label: "" },
      { type: "SUPPLIER_PAYMENT", id: 12, label: 7 },
      { type: "SUPPLIER_PAYMENT", id: 12, label: "   " },
      null,
      "text",
      { type: "GOODS_RETURN", id: 5, label: "GRR-0005" },
    ],
  }));
  assert.deepEqual(links, [{ label: "GRR-0005", path: "/goods-returns/5" }]);
});

test("extractUnpostBlockers: non-array / missing data returns []", () => {
  assert.deepEqual(extractUnpostBlockers(null), []);
  assert.deepEqual(extractUnpostBlockers(undefined), []);
  assert.deepEqual(extractUnpostBlockers("boom"), []);
  assert.deepEqual(extractUnpostBlockers(new Error("بلا data")), []);
  assert.deepEqual(extractUnpostBlockers(errorWithData(null)), []);
  assert.deepEqual(extractUnpostBlockers(errorWithData({ error: "x" })), []);
  assert.deepEqual(
    extractUnpostBlockers(errorWithData({ blockers: { type: "GOODS_RETURN", id: 5, label: "x" } })),
    [],
  );
  assert.deepEqual(extractUnpostBlockers(errorWithData({ blockers: "x" })), []);
});
