/**
 * PRET-M6d — «إخراج البضاعة المستلمة عند الترحيل» في مرتجع الفاتورة.
 *
 * السؤال يقع عند الترحيل حيث تتحرّك البضاعة فعلاً، مرآة `receiveOnPostPrompt`
 * في الاستلام: المحرّر ينشئ المسودّة بلا سؤال، و`post-to-accounting` هو الذي
 * يحسم `ship_goods_on_post` (docs/decisions/purchase_returns_split.md §3.2 و§3.8).
 *
 * مصدرٌ واحد لمسارَي الترحيل (شريط أدوات المحرّر · لوحة «المحاسبة والقيد»)؛
 * نسختان تفترقان يوماً في الشرط أو في الافتراضي أو في حساب Y.
 */
import React from "react";
import { formatQuantity } from "@/utils/formatNumber";
import { purchaseInvoiceApi } from "@/services/purchaseInvoiceApi";
import {
  returnReceivedPortion,
  returnShipPromptNeeded,
  type ReturnableLineForShip,
  type ReturnGoodsOnPostSetting,
  type ReturnMode,
  type ReturnShipLine,
} from "@/utils/purchaseReturnSplit";

export type { ReturnGoodsOnPostSetting };

type ConfirmFn = (opts: {
  title?: string;
  message: React.ReactNode;
  confirmText?: string;
  danger?: boolean;
}) => Promise<boolean>;

/** ما يلزم القرار من الفاتورة — الشكل المشترك بين DTO الخادم و`Invoice` المحوَّلة. */
export interface ReturnOnPostInvoice {
  isReturn: boolean;
  returnMode?: ReturnMode | null;
  originalInvoiceId?: string | number | null;
  isPosted?: boolean;
  /** قيمة `ship_goods_on_post` المحفوظة على المرتجع — افتراض المربّع. */
  shipGoodsOnPost?: boolean;
  items: ReturnShipLine[];
}

export interface ReturnShipDecision {
  cancelled: boolean;
  shipGoodsOnPost?: boolean;
}

/**
 * يسأل عن إخراج Y من المخزن. يعيد الاختيار، أو `null` إن ألغى المستخدم.
 *
 * المربّع غير مُتحكَّم به (`defaultChecked`) عمداً كشقيقه في الاستلام: الحوار
 * يُرسم في مزوّد خارج هذا المكوّن، فربطه بحالة React هنا يعني إعادة رسمه مع
 * كل نقرة.
 */
export async function askReturnOnPost(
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

/**
 * قرار المسارين: يجلب `returnable-lines` فقط حين تتحقّق بقية الشروط (مرتجع
 * فاتورة، أصل، غير مرحّل، إعداد «ask»)، ثم يحسب Y ويسأل.
 *
 * `setting`: قيمة `return_goods_on_post` الخام كما وصلت، بلا تحويل من المستدعي:
 *  - `null` = تعذّر جلب الإعدادات ⇒ لا نافذة ويُرحَّل بلا الحقل.
 *  - `undefined` = ردٌّ ناجح بلا الحقل ⇒ «ask» (افتراض الخادم)، ويملك هذا
 *    الافتراضَ `returnShipPromptNeeded` وحده.
 *  - غير ذلك: القيمة المحفوظة.
 * المستدعي ينتظر وصول الإعدادات قبل التمرير، فـ«لم تصل بعد» ليست حالةً هنا.
 *
 * فشل جلب `returnable-lines` أو غياب Y لا يحجب الترحيل: يُرسَل بلا
 * `ship_goods_on_post` ويبقى الخادم المرجع النهائي. `cancelled` وحدها تعني
 * «لا ترحيل ولا طلب».
 */
export async function resolveReturnShipOnPost(input: {
  confirm: ConfirmFn;
  invoice: ReturnOnPostInvoice;
  setting: ReturnGoodsOnPostSetting | null | undefined;
}): Promise<ReturnShipDecision> {
  const { invoice } = input;
  const base = {
    isReturn: invoice.isReturn,
    returnMode: invoice.returnMode,
    hasOriginal:
      invoice.originalInvoiceId !== null
      && invoice.originalInvoiceId !== undefined
      && String(invoice.originalInvoiceId).trim() !== "",
    isPosted: Boolean(invoice.isPosted),
    setting: input.setting,
  };

  // شرطٌ رخيص قبل الشبكة: لا نطلب returnable-lines لحالةٍ لن يُسأل فيها أصلاً.
  if (!returnShipPromptNeeded({ ...base, receivedQty: 1 })) {
    return { cancelled: false };
  }

  let returnable: ReturnableLineForShip[];
  try {
    const data = await purchaseInvoiceApi.getReturnableLines(
      Number(invoice.originalInvoiceId),
    );
    returnable = data.lines;
  } catch (error) {
    console.warn(
      "[purchase-return] تعذّر جلب returnable-lines — يُرحَّل بلا ship_goods_on_post",
      error,
    );
    return { cancelled: false };
  }

  const receivedQty = returnReceivedPortion(invoice.items, returnable);
  if (!returnShipPromptNeeded({ ...base, receivedQty })) {
    return { cancelled: false };
  }

  const answer = await askReturnOnPost(
    input.confirm,
    receivedQty,
    invoice.shipGoodsOnPost !== false,
  );
  if (answer === null) return { cancelled: true };
  return { cancelled: false, shipGoodsOnPost: answer };
}
