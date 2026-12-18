/**
 * PRET-UNPOST-BLOCKER-LINKS: روابط المستندات المانعة في جسم 400 الذي يرميه
 * `handle` في `services/purchaseInvoiceApi.ts` (يحمل `data` = جسم JSON الخام).
 * وحدة نقية تُختبر عبر `node --test`.
 */
// ‏`.ts` صريحةً كما في entityLinks.ts لأن `node --test` يشغّل هذا الملف مباشرةً.
import { entityPathForReference } from "./entityLinks.ts";

export interface UnpostBlockerLink {
  label: string;
  path: string | null;
}

interface RawBlocker {
  type: string;
  id: number;
  label: string;
}

function isRawBlocker(value: unknown): value is RawBlocker {
  if (value == null || typeof value !== "object") return false;
  const blocker = value as Record<string, unknown>;
  if (typeof blocker.type !== "string") return false;
  if (typeof blocker.id !== "number" || !Number.isInteger(blocker.id)) return false;
  if (typeof blocker.label !== "string" || blocker.label.trim() === "") return false;
  return true;
}

export function extractUnpostBlockers(e: unknown): UnpostBlockerLink[] {
  if (e == null || typeof e !== "object") return [];
  const data = (e as { data?: unknown }).data;
  if (data == null || typeof data !== "object") return [];
  const blockers = (data as { blockers?: unknown }).blockers;
  if (!Array.isArray(blockers)) return [];

  const links: UnpostBlockerLink[] = [];
  for (const raw of blockers) {
    if (!isRawBlocker(raw)) continue;
    links.push({
      label: raw.label,
      path: entityPathForReference(raw.type, raw.id),
    });
  }
  return links;
}
