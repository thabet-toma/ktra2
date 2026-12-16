/**
 * PRET-M6d — «إخراج البضاعة المستلمة عند الترحيل» في مرتجع الفاتورة.
 *
 * السؤال يقع عند الترحيل حيث تتحرّك البضاعة فعلاً، مرآة `receiveOnPostPrompt`
 * في الاستلام: المحرّر ينشئ المسودّة بلا سؤال، و`post-to-accounting` هو الذي
 * يحسم `ship_goods_on_post` (docs/decisions/purchase_returns_split.md §3.2 و§3.8).
 *
 * مصدرٌ واحد لمسارَي الترحيل (شريط أدوات المحرّر · لوحة «المحاسبة والقيد»)؛
 * نسختان تفترقان يوماً في الشرط أو في الافتراضي أو في حساب Y. نواة القرار بلا DOM
 * `resolveReturnShipOnPost` تسكن `utils/purchaseReturnSplit.ts` كي تُختبر بلا DOM،
 * وهنا غلافها الذي يربطها بالشبكة والسؤال.
 */
import React from "react";
import { formatQuantity } from "@/utils/formatNumber";
import { purchaseInvoiceApi } from "@/services/purchaseInvoiceApi";
import { resolveReturnShipOnPost as resolveReturnShipOnPostCore } from "@/utils/purchaseReturnSplit";
import type {
  ReturnGoodsOnPostSetting,
  ReturnOnPostInvoice,
  ReturnShipDecision,
} from "@/utils/purchaseReturnSplit";

type ConfirmFn = (opts: {
  title?: string;
  message: React.ReactNode;
  confirmText?: string;
  danger?: boolean;
}) => Promise<boolean>;

/**
 * يسأل عن إخراج Y من المخزن. يعيد الاختيار، أو `null` إن ألغى المستخدم.
 *
 * المربّع غير مُتحكَّم به (`defaultChecked`) عمداً كشقيقه في الاستلام: الحوار
 * يُرسم في مزوّد خارج هذا المكوّن، فربطه بحالة React هنا يعني إعادة رسمه مع
 * كل نقرة.
 */
async function askReturnOnPost(
  confirm: ConfirmFn,
  receivedQty: number,
  defaultValue: boolean,
): Promise<boolean | null> {
  const choice = { value: defaultValue };
  const accepted = await confirm({
    title: "ترحيل مرتجع الفاتورة",
    danger: false,
    confirmText: "ترحيل",
    message: (
      <div className="space-y-3 text-start">
        <p>
          إخراج {formatQuantity(receivedQty)} من المخزن الآن؟
        </p>
        <p className="text-xs text-[var(--color-text-muted)]">
          يُنشأ مرتجع إرسالية تلقائياً للكمية المستلمة. بدون الإخراج يُرفض
          الترحيل حتى تُنشئ مرتجع إرسالية.
        </p>
        <label className="flex items-start gap-2 cursor-pointer">
          <input
            type="checkbox"
            defaultChecked={defaultValue}
            onChange={(e) => { choice.value = e.currentTarget.checked; }}
            className="mt-1"
          />
          <span>
            <b>إخراج البضاعة المستلمة عند الترحيل</b>
          </span>
        </label>
      </div>
    ),
  });
  return accepted ? choice.value : null;
}

/** غلاف `resolveReturnShipOnPost` النقيّ: يربط جلب `returnable-lines` ونافذة التأكيد. */
export async function resolveReturnShipOnPost(input: {
  confirm: ConfirmFn;
  invoice: ReturnOnPostInvoice;
  setting: ReturnGoodsOnPostSetting | null | undefined;
}): Promise<ReturnShipDecision> {
  return resolveReturnShipOnPostCore({
    invoice: input.invoice,
    setting: input.setting,
    getReturnableLines: async (originalInvoiceId) =>
      (await purchaseInvoiceApi.getReturnableLines(originalInvoiceId)).lines,
    ask: (receivedQty, defaultValue) =>
      askReturnOnPost(input.confirm, receivedQty, defaultValue),
  });
}
