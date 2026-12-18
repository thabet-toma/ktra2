import React from "react";
import { openInNewTab } from "@/utils/openInNewTab";
import type { UnpostBlockerLink } from "@/utils/unpostBlockers";

interface Props {
  links: UnpostBlockerLink[];
}

/** يعرض المستندات المانعة روابطَ تفتح كلًّا منها؛ وما لا مسار له يُعرض نصاً. */
export const UnpostBlockerLinks: React.FC<Props> = ({ links }) => {
  if (!links.length) return null;
  return (
    <div data-testid="unpost-blocker-links" className="mt-1 text-sm">
      <span className="font-medium">المستندات المانعة:</span>
      <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
        {links.map((link, index) => {
          const path = link.path;
          return path ? (
            <a
              key={`${path}-${index}`}
              href={path}
              onClick={(e) => {
                e.preventDefault();
                openInNewTab(path, link.label);
              }}
              className="underline hover:no-underline"
            >
              {link.label}
            </a>
          ) : (
            <span key={`label-${index}`}>{link.label}</span>
          );
        })}
      </div>
    </div>
  );
};
