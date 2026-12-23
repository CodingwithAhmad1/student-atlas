import type { NationalityOverlay } from "../types";

/**
 * Kazakhstan — nationality overlay (Tier B).
 *
 * Visa-free travel profiles and nationality-dependent callouts are generated
 * from traits/nationality-traits.ts. Only hand-written extras live here: every
 * callout needs a [CITE: id] or `practical: true` (then no numbers).
 */
const overlay: NationalityOverlay = {
  "work": {
    "post-study-work": {
      US: {
        callouts: [],
      },
      UK: {
        callouts: [],
      },
      AU: {
        callouts: [],
      },
    },
  },
};

export default overlay;
