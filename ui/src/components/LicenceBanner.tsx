import { Link } from "react-router-dom";

import { Banner } from "@/components/edition";
import { licenceWordsOn, useCloud } from "../cloud";
import { useLicence } from "../licence";
import { licenceDate } from "./LicencePanel";

/** One line above the page when the licence ended or the cell has more people than it covers. Nothing
 *  stops working: adding people is what pauses. Links to the Enterprise licence tab. */
export default function LicenceBanner() {
  const { state } = useLicence();
  useCloud();   // renders again when /health lands: the banner shows only on a cell it has shown to be self-hosted
  if (!licenceWordsOn()) return null;   // Tares Cloud needs no licence, and a cell /health has not shown to be self-hosted says nothing
  if (!state || (!state.expired && !state.over_seats)) return null;
  const to = "/settings?tab=licence";
  const words = state.expired
    ? `The enterprise licence ended on ${licenceDate(state.expires)}. Everything keeps working; adding people is paused until it is renewed.`
    : `This workspace has ${state.used} people and the licence covers ${state.seats}. Adding people is paused.`;
  return (
    <Banner tone="warn" data-testid="licence-banner" data-print="hide" className="mb-4 border-x-0 border-t-0"
            action={<Link to={to} className="text-foreground! underline! decoration-border! underline-offset-[3px]" data-testid="licence-banner-link">Open the licence</Link>}>
      {words}
    </Banner>
  );
}
