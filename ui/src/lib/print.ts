import * as React from "react";
import { flushSync } from "react-dom";

// Printing (TR-1677): what a page that prints differently from the screen asks. The look of the printed
// page is the print block at the end of styles.css.
//
// The browser's Print and window.print() fire `beforeprint` before the pages are laid out. The "print"
// media query covers print media asked for with no print under way, as a test does.

let at: number | null = null;
const readers = new Set<() => void>();
let stop: (() => void) | undefined;

function set(next: number | null) {
  if (next === at) return;
  at = next;
  // on the page before the browser lays the pages out
  flushSync(() => readers.forEach((read) => read()));
}

function listen() {
  const media = window.matchMedia("print");
  const begin = () => set(Date.now());
  const end = () => set(null);
  const change = () => set(media.matches ? (at ?? Date.now()) : null);
  window.addEventListener("beforeprint", begin);
  window.addEventListener("afterprint", end);
  media.addEventListener("change", change);
  at = media.matches ? Date.now() : null;
  return () => {
    window.removeEventListener("beforeprint", begin);
    window.removeEventListener("afterprint", end);
    media.removeEventListener("change", change);
    at = null;
  };
}

function subscribe(read: () => void) {
  if (readers.size === 0) stop = listen();
  readers.add(read);
  return () => {
    readers.delete(read);
    if (readers.size === 0) stop?.();
  };
}

/** When the print under way was asked for, in milliseconds, or null on screen. */
export function usePrintedAt(): number | null {
  return React.useSyncExternalStore(subscribe, () => at);
}

/** While the page is printed it wears the light paper palette, whatever theme is on screen. Painted
 *  only: applyTheme (theme.ts) would keep it as the browser's choice. */
export function useLightPrint(): void {
  const printing = usePrintedAt() !== null;
  React.useLayoutEffect(() => {
    if (!printing) return;
    const root = document.documentElement;
    const was = root.getAttribute("data-theme");
    root.setAttribute("data-theme", "light");
    return () => {
      if (was === null) root.removeAttribute("data-theme");
      else root.setAttribute("data-theme", was);
    };
  }, [printing]);
}

/** The week columns a printed page holds. A table with more prints as one block under another. */
export const PRINT_WEEKS = 8;

/** Where each printed block of a table with a column per week starts, when `weeks` columns do not fit a
 *  page and the page is being printed. Null: one table, as on screen. */
export function useWeekBlocks(weeks: number): number[] | null {
  const printing = usePrintedAt() !== null;
  if (!printing || weeks <= PRINT_WEEKS) return null;
  return Array.from({ length: Math.ceil(weeks / PRINT_WEEKS) }, (_, i) => i * PRINT_WEEKS);
}
