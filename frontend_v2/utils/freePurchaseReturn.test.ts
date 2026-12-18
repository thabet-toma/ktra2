import assert from "node:assert/strict";
import test from "node:test";

import {
  buildFreeReturnLines,
  summarizeFreeReturn,
  validateFreeReturnLines,
  type FreeReturnLine,
} from "./freePurchaseReturn.ts";

test("summarizeFreeReturn: case 12 — 1 × 90 at 16% vat", () => {
  const summary = summarizeFreeReturn(
    [{ product_id: "11", product_name: "صنف", quantity: "1", unit_price: "90" }],
    "16",
  );
  assert.deepEqual(summary, { subtotal: 90, vat: 14.4, total: 104.4 });
});

test("validateFreeReturnLines: serialized quantity 2 with one serial is rejected", () => {
  const line: FreeReturnLine = {
    product_id: "11",
    product_name: "متتبّع",
    quantity: "2",
    unit_price: "90",
    warehouse: 5,
    is_serialized: true,
    serials: ["SN-001"],
  };
  const err = validateFreeReturnLines([line], { hasWarehouses: true });
  assert.equal(
    err,
    "البند «متتبّع»: عدد الأرقام التسلسلية (1) لا يطابق الكمية (2).",
  );
});

test("validateFreeReturnLines: serialized fractional quantity is rejected", () => {
  const line: FreeReturnLine = {
    product_id: "11",
    product_name: "متتبّع",
    quantity: "1.5",
    unit_price: "90",
    warehouse: 5,
    is_serialized: true,
    serials: ["SN-001"],
  };
  const err = validateFreeReturnLines([line], { hasWarehouses: true });
  assert.equal(
    err,
    "المنتج «متتبّع» يتتبّع أرقاماً تسلسلية — الكمية (1.5) يجب أن تكون عدداً صحيحاً.",
  );
});

test("buildFreeReturnLines: serials only on serialized lines", () => {
  const plain: FreeReturnLine = {
    product_id: "11",
    product_name: "عادي",
    quantity: "1",
    unit_price: "10",
    warehouse: 5,
    is_serialized: false,
    serials: ["SHOULD-NOT-SEND"],
  };
  const tracked: FreeReturnLine = {
    product_id: "12",
    product_name: "متتبّع",
    quantity: "2",
    unit_price: "20",
    warehouse: 5,
    is_serialized: true,
    serials: ["SN-001", "SN-002"],
  };
  const built = buildFreeReturnLines([plain, tracked], "16");
  assert.equal(built.length, 2);
  assert.equal("serials" in built[0], false);
  assert.deepEqual(built[1].serials, ["SN-001", "SN-002"]);
  assert.deepEqual(built[0], {
    product: 11,
    quantity: "1",
    unit_price: "10",
    vat_percent: "16",
    warehouse: 5,
  });
});

test("validateFreeReturnLines: missing warehouse only when the tenant has warehouses", () => {
  const line: FreeReturnLine = {
    product_id: "11",
    product_name: "صنف",
    quantity: "1",
    unit_price: "90",
    is_serialized: false,
  };
  const err = validateFreeReturnLines([line], { hasWarehouses: true });
  assert.ok(err && err.includes("المستودع"));
  assert.equal(validateFreeReturnLines([line], { hasWarehouses: false }), null);
});

test("summarizeFreeReturn and buildFreeReturnLines ignore blank lines", () => {
  const lines: FreeReturnLine[] = [
    { product_id: "", product_name: "", quantity: "3", unit_price: "7" },
    { product_id: "11", product_name: "صنف", quantity: "2", unit_price: "50" },
    { product_id: "", product_name: "", quantity: "4", unit_price: "9" },
  ];
  assert.deepEqual(summarizeFreeReturn(lines, "10"), {
    subtotal: 100,
    vat: 10,
    total: 110,
  });
  const built = buildFreeReturnLines(lines, "10");
  assert.equal(built.length, 1);
  assert.equal(built[0].product, 11);
});

test("validateFreeReturnLines ignores a trailing blank line with only a warehouse", () => {
  const lines: FreeReturnLine[] = [
    { product_id: "11", product_name: "صنف", quantity: "1", unit_price: "90", warehouse: 5 },
    { product_id: "", product_name: "", quantity: "1", unit_price: "", warehouse: 5 },
  ];
  assert.equal(validateFreeReturnLines(lines, { hasWarehouses: true }), null);
});
