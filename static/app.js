/** Start the workspace once the view modules have installed their controls. */

import { startInvestigationReview } from "./js/investigation-review.js";
import { refreshEvidenceInventory } from "./js/evidence.js";
import { restoreFindingEditor } from "./js/findings.js";
import { currentView, restoreView } from "./js/navigation.js";
import { loadPins } from "./js/pins.js";
import { syncThreadSelection } from "./js/timeline.js";

window.addEventListener("hashchange", restoreView);
if (window.matchMedia("(max-width: 700px)").matches) document.querySelector(".source-tree").open = false;
refreshEvidenceInventory();
restoreFindingEditor();
syncThreadSelection();
restoreView();
startInvestigationReview();
if (currentView !== "pins") loadPins();
