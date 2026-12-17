/**
 * مرتجعات الإرساليات (GRR) — مستند إخراج بضاعة مستلمة من المخزن مقابل إرسالية.
 *
 * المسار `logistics/goods-returns/` يقبل GET/POST/DELETE فقط (لا PUT/PATCH).
 * الإنشاء يستقبل `post` منطقياً صارماً: true يُرحّل في المعاملة نفسها،
 * وfalse يُنشئ مسودّة. الأرقام التسلسلية إن غابت يختارها الخادم عند الترحيل.
 */
import {
  apiDelete,
  apiGetList,
  apiGetObject,
  apiPostObject,
} from "./restApi";
import { resolveTenantId } from "../utils/tenantContext";

const BASE = "logistics/goods-returns/";
const tid = () => resolveTenantId();

export type GoodsReturnStatus = "draft" | "posted" | "void";

export interface GoodsReturnListDto {
  id: number;
  return_number: string;
  return_date: string;
  status: GoodsReturnStatus;
  invoice: number | null;
  invoice_number: string | null;
  receipt: number | null;
  receipt_number: string | null;
  partner: number | null;
  partner_name: string;
  journal: number | null;
  auto_created_by: number | null;
  notes: string;
  lines_count: number;
  total_quantity: string;
  created_at: string;
  updated_at: string;
}

export interface GoodsReturnLineDto {
  id: number;
  receipt_line: number | null;
  item: number | null;
  item_name: string | null;
  product: number;
  product_name: string | null;
  warehouse: number | null;
  warehouse_name: string | null;
  quantity: string;
  clearing_unit_cost: string | null;
  serials: string[];
  movement: number | null;
}

export interface GoodsReturnDto extends GoodsReturnListDto {
  lines: GoodsReturnLineDto[];
}

export interface GoodsReturnCreatePayload {
  invoice?: number;
  receipt?: number;
  return_date?: string;
  notes?: string;
  post?: boolean;
  lines: Array<{
    receipt_line: number;
    quantity: string;
    warehouse?: number;
    serials?: string[];
  }>;
}

export async function list(params?: {
  receipt?: number;
  invoice?: number;
  status?: GoodsReturnStatus;
}): Promise<GoodsReturnListDto[]> {
  return apiGetList(BASE, { tenantId: tid(), query: params });
}

export async function get(id: number): Promise<GoodsReturnDto> {
  return apiGetObject(`${BASE}${id}/`, { tenantId: tid() });
}

export async function create(
  payload: GoodsReturnCreatePayload
): Promise<GoodsReturnDto> {
  return apiPostObject(BASE, payload, { tenantId: tid() });
}

export async function post(id: number): Promise<GoodsReturnDto> {
  return apiPostObject(`${BASE}${id}/post/`, {}, { tenantId: tid() });
}

export async function voidReturn(id: number): Promise<GoodsReturnDto> {
  return apiPostObject(`${BASE}${id}/void/`, {}, { tenantId: tid() });
}

export async function deleteDraft(id: number): Promise<void> {
  return apiDelete(`${BASE}${id}/`, { tenantId: tid() });
}

export const goodsReturnsApi = {
  list,
  get,
  create,
  post,
  voidReturn,
  deleteDraft,
};
