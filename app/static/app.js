/* Radius frontend — plain JS, no build step. Talks to /api/search. */

const $ = (id) => document.getElementById(id);

/* The current search origin, { name, lat, lon }: picked from the
   /api/geocode suggestions, resolved by the browser's geolocation, or
   restored from what this device remembers. null until the visitor has
   one — there is NO default town, and without a location no flight search
   is made (the first line of search()). */
let currentLoc = null;
/* Which answer about the location still counts. The "use my location" path
   is two awaits long (the position, then /api/reverse); it takes a new
   number when it starts and gives up if the number has moved on. It moves
   on with every NEW "use my location" attempt, every town chosen by hand
   and every Forget — so an older lookup that completes after any of them
   neither searches nor saves: the latest thing the visitor did wins. */
let locGen = 0;

/* The chosen destination. Users can pick from suggestions OR type a raw
   3-letter IATA code directly — both work. Never remembered: it is the
   trip, not the traveller. */
const DEFAULT_DEST = "ARN";
let currentDest = DEFAULT_DEST;

/* Escape provider-derived strings before innerHTML interpolation. Airline
   and airport names come from external APIs — trusted today, but "the
   current supplier is nice" is not a security model. */
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
));
const RATING_EXPLAINER = "Our editorial rating of the overall flying experience — seat, service, fees, reliability — from 2.0 (bare-bones budget) to 5.0 (premium full-service).";
const BAG_UNKNOWN_EXPLAINER = "No checked-bag price is available for this fare through our data — the airline may still sell one. The true cost and score leave the bag out.";
const PROVISIONAL_EXPLAINER = "It ranks first using the prices we could confirm; the order may change once the bag is priced.";
const KNOWN_COST_EXPLAINER = "Checked-bag price unavailable; total may increase.";

const safeHttpUrl = (u) => (typeof u === "string" && /^https?:\/\//i.test(u)) ? u : "";

/* ---------- travellers ----------
   The stepper is a number on the page, nothing more: − and + change what it
   shows and never search (one request per click would burn the provider's
   quota on the way from 1 to 4). A search — started by Apply or by any
   other trigger — always asks for the number SHOWN, so the form and the
   request can't disagree and there is one search path. Apply is enabled
   exactly while the number shown differs from the party of the last search
   STARTED: finishing an older response never "uses up" a newer, unapplied
   choice. Everything a result says about its party comes from the response
   (data.adults, cost.passengers), never from this number. */
const ADULTS_MIN = 1, ADULTS_MAX = 9;
let adultsShown = 1;
let adultsSearched = 1;
const adultsLabel = (n) => `${n} adult${n === 1 ? "" : "s"}`;
function syncTravellers() {
  $("adultsOut").textContent = adultsShown;
  $("adultsUnit").textContent = adultsShown === 1 ? "adult" : "adults";
  $("adultsMinus").disabled = adultsShown <= ADULTS_MIN;
  $("adultsPlus").disabled = adultsShown >= ADULTS_MAX;
  $("adultsApply").disabled = adultsShown === adultsSearched;
}
function stepAdults(by) {
  adultsShown = Math.min(ADULTS_MAX, Math.max(ADULTS_MIN, adultsShown + by));
  syncTravellers();
}

/* ---------- remembered on this device ----------
   ONE localStorage key holding one JSON object: the start location and the
   settings that describe the traveller rather than the trip — radius,
   trip length, the four chips, minimum comfort, adults. Not the dates
   (they go stale), not the destination, not the ranking weights. It is
   browser storage, not an account: the server learns nothing from it that
   the page doesn't already send with each search.

   Reading trusts nothing. Unparsable JSON, something that isn't an object,
   another version: all ignored. Each field must be one of its control's
   ACTUAL choices — read from the control, so the two can't drift — or that
   field is ignored and the default stands; the location is taken or left
   as one unit, so a bad coordinate can never give half an origin. Writing
   puts the whole validated object back, which is how a broken stored
   value gets replaced. Every access to localStorage is in its own
   try/catch: a private window or blocked storage leaves the page working
   exactly as before, remembering nothing. Two tabs: the last writer wins.
   Storing never starts a search. */
const PREFS_KEY = "radius.prefs.v1";
const CHIP_PREFS = { fDirect: "direct", fNoLcc: "noLcc", fBag: "bag", fParking: "parking" };
let prefs = { v: 1 };
let storageWorks = true;     // false once an access to localStorage has thrown

const validLocation = (l) => !!l && typeof l === "object"
  && typeof l.name === "string" && l.name.trim() !== "" && l.name.length <= 200   // MAX_LOCATION_NAME
  && typeof l.lat === "number" && Number.isFinite(l.lat) && Math.abs(l.lat) <= 90
  && typeof l.lon === "number" && Number.isFinite(l.lon) && Math.abs(l.lon) <= 180;

function readPrefs() {
  const out = { v: 1 };
  let raw = null;
  try { raw = localStorage.getItem(PREFS_KEY); } catch { storageWorks = false; return out; }
  if (raw === null) return out;
  let o;
  try { o = JSON.parse(raw); } catch { return out; }
  if (!o || typeof o !== "object" || Array.isArray(o) || o.v !== 1) return out;
  if (validLocation(o.location)) out.location = { name: o.location.name, lat: o.location.lat, lon: o.location.lon };
  const r = $("radius");
  if (Number.isInteger(o.radius) && o.radius >= +r.min && o.radius <= +r.max && (o.radius - +r.min) % +r.step === 0) out.radius = o.radius;
  const tripChoices = [...$("tripDays").options].map((x) => +x.value);
  if (Number.isInteger(o.tripDays) && tripChoices.includes(o.tripDays)) out.tripDays = o.tripDays;
  const comfortChoices = [...$("fComfort").options].map((x) => (x.value === "" ? null : +x.value));
  if ((o.minComfort === null || typeof o.minComfort === "number") && comfortChoices.includes(o.minComfort)) out.minComfort = o.minComfort;
  for (const name of Object.values(CHIP_PREFS)) if (typeof o[name] === "boolean") out[name] = o[name];
  if (Number.isInteger(o.adults) && o.adults >= ADULTS_MIN && o.adults <= ADULTS_MAX) out.adults = o.adults;
  return out;
}

/* The footer's sentence is a claim about this browser: it shows only while
   storage is not known to be unavailable. */
const syncRememberLine = () => { $("rememberLine").hidden = !storageWorks; };

/* Merge and write. true = the browser took it (and whatever was stored
   before — a location Forget could not remove included — is replaced).
   The WHOLE object is written, so a successful write of anything stores
   the location too when there is one: a location whose own write failed
   is remembered from the next write that works, and the note says so from
   that moment. A failed write changes nothing that was stored, so it
   leaves the note alone (the picker hides it when the failed write was the
   location's own). */
function savePrefs(patch) {
  Object.assign(prefs, patch);
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    storageWorks = false;
    syncRememberLine();
    return false;
  }
  storageWorks = true;
  syncRememberLine();
  $("forgetFailNote").hidden = true;
  $("rememberNote").hidden = !prefs.location;
  return true;
}

/* A stored name may be at most this long (validLocation). A longer display
   name is shortened — the coordinates are what was chosen and are kept —
   so that a location saved today is never rejected on the next visit. */
const MAX_LOCATION_NAME = 200;
const fitLocationName = (name) => (typeof name === "string" && name.length > MAX_LOCATION_NAME
  ? name.slice(0, MAX_LOCATION_NAME - 1) + "…" : name);

/* Forget: remove the key; if the browser refuses that, overwrite it with an
   empty object, which reads back as nothing remembered. false = neither
   worked, and the caller says so — the visitor asked for their location to
   be erased and must not be told it was when it wasn't. */
function clearStoredPrefs() {
  prefs = { v: 1 };
  try { localStorage.removeItem(PREFS_KEY); return true; } catch { /* the next best thing */ }
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); return true; } catch { return false; }
}
const FORGET_FAILED = "This browser wouldn't clear the saved location — it may come back when you reload the page.";

const state = () => ({
  loc: currentLoc,
  adults: adultsShown,
  radius: +$("radius").value,
  destination: resolveDestination(),
  date: $("date").value,
  returnDate: $("returnDate").value || null,
  tripDays: +$("tripDays").value,
  filters: {
    direct_only: $("fDirect").getAttribute("aria-pressed") === "true",
    exclude_low_cost: $("fNoLcc").getAttribute("aria-pressed") === "true",
    return_arrive_before: $("fHomeBy").value || null,
    include_parking: $("fParking").getAttribute("aria-pressed") === "true",
    min_comfort: $("fComfort").value ? +$("fComfort").value : null,
    depart_after: $("fDepart").value || null,
    include_bag: $("fBag").getAttribute("aria-pressed") === "true",
  },
  weights: {
    cost: +$("wCost").value,
    time: +$("wTime").value,
    comfort: +$("wComfort").value,
    directness: +$("wDirect").value,
  },
});

/* ---------- formatting ---------- */
const fmtH = (min) => `${Math.floor(min / 60)}h ${String(min % 60).padStart(2, "0")}m`;
const fmtReadout = (min) => `${Math.floor(min / 60)}H${String(min % 60).padStart(2, "0")}`;
const fmtTime = (iso) => iso.slice(11, 16);
const eur = (n) => `€${Math.round(n)}`;

/* Locale-independent spelling of a native date input's value. The browser
   renders the field in ITS locale (mm/dd/yyyy on some machines), so the
   field's LABEL carries the chosen day spelled out from the ISO value
   alone: weekday + day + short month, the year only when it isn't this year
   — as ’27, two digits, so the label stays short. Weekday via Date.UTC +
   getUTCDay — calendar arithmetic, no locale, no timezone (never
   toLocaleDateString). English names for now; NL/DE i18n is Phase 3. */
const DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const fmtDateEcho = (iso) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  if (!m) return "";
  const y = +m[1], mo = +m[2], d = +m[3];
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return "";
  const year = y === new Date().getFullYear() ? "" : ` \u2019${String(y).slice(-2)}`;
  return `${DAY_NAMES[dt.getUTCDay()]} ${d} ${MONTH_NAMES[mo - 1]}${year}`;
};
/* Whole calendar days, timezone-free: an ISO date as a day number via
   Date.UTC — never local Date subtraction, which a DST shift makes 23 or 25
   hours long. NaN for anything that is not a complete YYYY-MM-DD. */
const dayNumber = (iso) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  return m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) / 86400000 : NaN;
};
const isoFromDayNumber = (n) => new Date(n * 86400000).toISOString().slice(0, 10);

/* "DEPARTURE · FRI 30 OCT": the name span ends in the separator and the date
   span holds the day, so a label that must wrap breaks between the two —
   name above, date below — never inside the date. The return label reads
   "Return (optional)" while empty. */
const syncDateEcho = () => {
  const out = fmtDateEcho($("date").value);
  $("dateLabelName").textContent = out ? "Departure ·" : "Departure";
  $("dateEcho").textContent = out;
  const back = fmtDateEcho($("returnDate").value);
  $("returnLabelName").textContent = back ? "Return ·" : "Return (optional)";
  $("returnDateEcho").textContent = back;
};

/* ---------- rendering ---------- */
function renderBoard(inRadius, outOfRadius, skippedDestination) {
  /* An in-range airport that is the destination stays on the board — it is
     in reach, and its drive time still matters — but was not searched: the
     row is marked "Destination only" beside the drive. */
  const row = (r, out) => {
    const isDest = !out && skippedDestination && r.airport.iata === skippedDestination;
    return `
    <div class="board-row${out ? " out" : ""}${isDest ? " dest" : ""}">
      <span class="board-iata">${esc(r.airport.iata)}</span>
      <span class="board-name">${esc(r.airport.name)}${isDest ? ` <span class="board-destination" data-testid="board-destination">Destination only</span>` : ""}</span>
      <span class="board-drive">${fmtH(r.drive_minutes)} · ${r.drive_km} km</span>
    </div>`;
  };
  const limit = `<div class="board-limit">range limit ${fmtReadout(+$("radius").value)}</div>`;
  $("board").innerHTML =
    inRadius.map((r) => row(r, false)).join("") +
    (outOfRadius.length ? limit + outOfRadius.slice(0, 4).map((r) => row(r, true)).join("") : "");
  // The title carries the count of airports actually on the board (in range).
  $("boardCount").textContent = ` · ${inRadius.length}`;
}

/* ---------- the board toggle ----------
   The board title is a disclosure button: collapsed hides the rows — never
   the coverage note or the range-limit strip. The choice is remembered under
   ONE localStorage key; storage that is absent, blocked or throwing (private
   mode, a strict browser) means expanded, and the toggle still works for the
   session. Every read and write sits in its own try/catch. */
const BOARD_KEY = "radius.board.collapsed";
function initBoardToggle() {
  const toggle = $("boardToggle");
  const board = $("board");
  const apply = (collapsed) => {
    board.classList.toggle("collapsed", collapsed);
    toggle.setAttribute("aria-expanded", String(!collapsed));
  };
  let collapsed = false;
  try { collapsed = localStorage.getItem(BOARD_KEY) === "1"; } catch { collapsed = false; }
  apply(collapsed);
  toggle.addEventListener("click", () => {
    collapsed = !collapsed;
    apply(collapsed);
    try { localStorage.setItem(BOARD_KEY, collapsed ? "1" : "0"); } catch { /* remembered for this session only */ }
  });
}

function renderCoverage(data) {
  const board = $("board");
  const existing = document.getElementById("covNote");
  if (!data.airports_in_radius.length && !data.airports_out_of_radius.length) {
    board.innerHTML = "";
    const html = `<div class="coverage-note" id="covNote">No airports found near ${esc(currentLoc.name)} — Radius currently covers the Netherlands, western Germany and Belgium. Coverage grows from here.</div>`;
    // One note, refreshed in place: a second empty search used to add a
    // second note, and the next success removed only one (review #4).
    if (existing) existing.outerHTML = html;
    else board.insertAdjacentHTML("beforebegin", html);
  } else if (existing) {
    existing.remove();
  }
}

/* ---------- no location yet ----------
   A first visit, or just after Forget: nothing has been searched and nothing
   will be until there is a location. The board and the results each say
   what to do; every note a previous response left is gone; the footer
   claims no data source. */
const START_PROMPT = "Choose where you start from, or use your location.";
function showFirstVisit() {
  const cov = document.getElementById("covNote");
  if (cov) cov.remove();
  $("board").innerHTML = `<div class="board-prompt" id="boardPrompt">${START_PROMPT}</div>`;
  $("boardCount").textContent = "";
  const results = $("results");
  results.classList.remove("updating");
  results.setAttribute("aria-busy", "false");
  results.innerHTML = `<div class="empty" id="startPrompt" data-testid="start-prompt">${START_PROMPT}</div>`;
  renderedKey = null;
  $("resultsTitle").textContent = "Flights";
  $("providerNote").textContent = "data: —";
  for (const n of ["hiddenNote", "failNote", "estNote", "quotaNote", "busyNote", "freshNote", "destNote"]) { $(n).hidden = true; $(n).innerHTML = ""; }
  announce("");
}

/* ---------- demo mode ----------
   The SERVER decides whether this is the demo (APP_ENV=demo: fictional
   fares, straight-line drive times); the page only shows what it is told.
   Told twice over: in demo mode the server sends this page with
   data-demo="true" on its <html> element — known before anything is drawn,
   and without a request, so a first visit still asks the server nothing —
   and every search response carries `demo`. Not told means no banner, no
   footer line and no "Try Amsterdam". */
function showDemo() {
  for (const id of ["demoBanner", "demoFooter", "demoTry"]) $(id).hidden = false;
}
function initDemo() {
  if (document.documentElement.dataset.demo === "true") showDemo();
}

/* The delta view: one sentence on the winning card explaining, in real
   units, why it outranked #2 — and what the win cost ("despite ...").
   House rule: no unexplained numbers, and no cherry-picking. The score gap
   decomposes exactly — each component contributes weight/Σw × Δnormalized
   × 100 points — so the sentence names the biggest true contributors, and
   the biggest counterweight when one exists. */
function whyLine(top, runner, weights) {
  const w = { cost: +weights.cost, time: +weights.time, comfort: +weights.comfort, directness: +weights.directness };
  const totalW = w.cost + w.time + w.comfort + w.directness;
  if (totalW <= 0) return "";
  /* An unknown bag price on either side means the two all-in totals aren't
     comparable. Cost then leaves the comparison entirely — no claim, no
     concession and no faint-margin wording may rest on it — and the
     sentence says so. */
  const costUncertain = !!(top.cost.bag_unknown || runner.cost.bag_unknown);
  const suffix = costUncertain ? " — bag price unknown, so cost isn't compared" : "";
  const gapPts = {};   // this component's contribution to the score gap
  for (const k of Object.keys(w)) {
    gapPts[k] = costUncertain && k === "cost"
      ? 0
      : ((top.breakdown[k] - runner.breakdown[k]) * w[k] / totalW) * 100;
  }
  const dur = (m) => (m >= 60 ? fmtH(m) : `${m}m`);
  const stops = (r) => r.flight.legs.reduce((n, l) => n + l.stops, 0);
  /* Real-unit phrasings; null = the delta rounds away to nothing visible. */
  const claims = {
    cost: () => { const d = Math.round(runner.cost.total_eur - top.cost.total_eur); return d > 0 ? `€${d} cheaper all-in` : null; },
    time: () => { const d = runner.door_to_door_minutes - top.door_to_door_minutes; return d > 0 ? `${dur(d)} faster door-to-door` : null; },
    comfort: () => { const d = top.comfort - runner.comfort; return d >= 0.1 ? `${d.toFixed(1)}★ more comfortable` : null; },
    directness: () => {
      const t = stops(top), u = stops(runner);
      if (t >= u) return null;
      return t === 0 ? `direct instead of ${u} stop${u === 1 ? "" : "s"}` : `${u - t} fewer stop${u - t === 1 ? "" : "s"}`;
    },
  };
  const concedes = {
    cost: () => { const d = Math.round(top.cost.total_eur - runner.cost.total_eur); return d > 0 ? `€${d} pricier` : null; },
    time: () => { const d = top.door_to_door_minutes - runner.door_to_door_minutes; return d > 0 ? `${dur(d)} slower` : null; },
    comfort: () => { const d = runner.comfort - top.comfort; return d >= 0.1 ? `${d.toFixed(1)}★ less comfort` : null; },
    directness: () => { const t = stops(top), u = stops(runner); return t > u ? `${t - u} more stop${t - u === 1 ? "" : "s"}` : null; },
  };
  const ranked = Object.entries(gapPts).sort((a, b) => b[1] - a[1]);
  const drivers = ranked.filter(([, v]) => v > 0.5).map(([k]) => claims[k]()).filter(Boolean).slice(0, 2);
  const worst = ranked[ranked.length - 1];
  const drag = worst[1] < -0.5 ? concedes[worst[0]]() : null;
  /* What #1 concedes, worst first, up to two — the tie sentences name them
     as a trade-off. The non-tie sentences keep the single worst drag above. */
  const drags = ranked.filter(([, v]) => v < -0.5).reverse().map(([k]) => concedes[k]()).filter(Boolean).slice(0, 2);
  const who = `#2 (${esc(runner.flight.airline_name)} from ${esc(runner.from_airport.airport.iata)})`;
  if (top.score - runner.score < 2) {
    /* A tie is a trade-off, and the sentence says what is traded: what #1
       wins, and what it gives up. Four shapes — both, wins only, concessions
       only (#1 ranks first on balance, so it must be clear it concedes
       something), neither. Cost, when uncertain, is already out of both. */
    if (drivers.length && drags.length) return `Tied with ${who}: ${drivers.join(" and ")}, but ${drags.join(" and ")}${suffix}.`;
    if (drivers.length) return `Tied with ${who} — edges it: ${drivers.join(" and ")}${suffix}.`;
    if (drags.length) return `Tied with ${who}: ranks first on balance, though ${drags.join(" and ")}${suffix}.`;
    return `Tied with ${who} — nothing meaningful separates them${suffix}.`;
  }
  if (!drivers.length) {
    /* With cost out of the comparison, the lead component is the best of
       the rest. If none of the rest carries a real gap, the whole score gap
       rests on cost — and cost rests on a bag nobody priced. Say exactly
       that, rather than dressing an unknown up as a fine margin. */
    const lead = costUncertain ? ranked.find(([k]) => k !== "cost") : ranked[0];
    if (costUncertain && lead[1] <= 0.5) {
      return `Ranks above ${who} on known cost only${drag ? ` despite ${drag}` : ""} — a bag price is missing, so treat the order as provisional.`;
    }
    /* A real score gap, but every winning delta sits below its printable
       threshold — e.g. a sub-0.1★ comfort edge over a tightly-packed field
       (tiny real difference, large normalized one). Calling that "virtually
       tied" would misstate a real gap (caught in review), and quoting
       normalized points would break the real-units rule — so say the edge
       is faint, with the honest bound. */
    const faint = {
      comfort: "a touch more comfortable (under 0.1★)",
      cost: "a touch cheaper (under €1 all-in)",
      time: "a touch faster door-to-door",
      directness: "slightly cleaner routing",
    }[lead[0]];
    return `Beats ${who} on fine margins — ${faint}${drag ? `, despite ${drag}` : ""}${suffix}.`;
  }
  return `Beats ${who}: ${drivers.join(" and ")}${drag ? ` — despite ${drag}` : ""}${suffix}.`;
}

/* The sentence for a response whose ONLY airport in reach was the
   destination itself — built from the response, never from the form, and
   only when airports_in_radius holds just that airport. Other airports in
   range that returned nothing, failed, or were filtered out are the
   ordinary empty state with its own notes, not this one. */
function destinationOnlyNote(data) {
  const inRange = data.airports_in_radius || [];
  const only = inRange.length === 1 && inRange[0].airport.iata === data.skipped_destination;
  if (data.results.length || !data.skipped_destination || !only) return "";
  return `${data.skipped_destination} is your destination and the only airport within your driving radius. Widen the radius or choose another destination.`;
}

function renderResults(data, weights, includeBag) {
  if (data.demo === true) showDemo();   // a demo response says so itself, however the page was served
  $("resultsTitle").textContent = `Flights · ${data.results.length} option${data.results.length === 1 ? "" : "s"}`;
  /* The footer describes the response on screen — party, airports searched,
     source — so a screenshot explains itself. From the response only. */
  const party = data.adults || 1;
  const nAirports = data.airports_in_radius.length;
  $("providerNote").textContent =
    `${adultsLabel(party)} · ${nAirports} airport${nAirports === 1 ? "" : "s"} · data: ${data.provider} provider`;

  const note = $("hiddenNote");
  if (data.hidden_by_filters > 0) {
    note.hidden = false;
    note.innerHTML = `${data.hidden_by_filters} flight${data.hidden_by_filters === 1 ? "" : "s"} hidden by your filters — <button id="clearFilters">show everything</button>`;
    $("clearFilters").onclick = clearFilters;
  } else {
    note.hidden = true;
  }

  const fail = $("failNote");
  if (data.failed_airports && data.failed_airports.length) {
    fail.hidden = false;
    fail.textContent = `Couldn't search ${data.failed_airports.join(", ")} — results may be incomplete. Check the server log for details.`;
  } else {
    fail.hidden = true;
  }

  /* Quota: airports the flight provider's search allowance would not have
     let us ask about before the deadline. Not a failure — nothing went
     wrong, the minute is spent — so it gets its own amber note naming them
     and the reset, plus a retry. The seconds figure arrived live (computed
     when the response was built) and counts down each second from there;
     the retry enables at zero, when a retry can actually get tokens. */
  const quota = $("quotaNote");
  clearInterval(quotaTimer);
  quotaTimer = null;
  if (data.rate_limited && data.rate_limited.length) {
    quota.hidden = false;
    const until = Date.now() + Math.max(0, +data.rate_limit_reset_seconds || 0) * 1000;
    quota.innerHTML = `Flight-data quota reached for ${data.rate_limited.map(esc).join(", ")} — try again <span id="quotaWhen"></span>. <button id="retrySearch">retry</button>`;
    $("retrySearch").onclick = () => search();
    const tick = () => {
      const left = Math.ceil((until - Date.now()) / 1000);
      $("quotaWhen").textContent = left > 0 ? `in about ${left} s` : "now";
      $("retrySearch").disabled = left > 0;
      if (left <= 0) { clearInterval(quotaTimer); quotaTimer = null; }
    };
    tick();
    if (until > Date.now()) quotaTimer = setInterval(tick, 1000);
  } else {
    quota.hidden = true;
  }

  /* Busy: a token was available but no connection slot came free before
     the deadline. The minute is not spent and nothing went wrong, so no
     countdown — just the airports and an always-enabled retry. */
  const busy = $("busyNote");
  if (data.busy_airports && data.busy_airports.length) {
    busy.hidden = false;
    busy.innerHTML = `Search capacity is busy for ${data.busy_airports.map(esc).join(", ")} — please retry shortly. <button id="retryBusy">retry</button>`;
    $("retryBusy").onclick = () => search();
  } else {
    busy.hidden = true;
  }

  /* The honesty note: when live road routing failed, the backend fell back to
     straight-line estimates and says so via drive_times_estimated. Drive
     times, fuel and door-to-door figures are then approximate — the user
     deserves to know before trusting a 5-minute margin. */
  const est = $("estNote");
  if (data.drive_times_estimated) {
    est.hidden = false;
    // In the demo the estimates are by design, not a fault: say so neutrally.
    // Outside it, an estimate means live road routing really was unavailable.
    est.textContent = data.demo === true
      ? "Demo: drive times are straight-line estimates, so door-to-door times and fuel costs are approximate."
      : "Live road routing was unavailable — drive times are straight-line estimates, so door-to-door times and fuel costs are approximate.";
  } else {
    est.hidden = true;
  }

  /* How old the fares are: each served airport says when its fares were
     fetched (the cache keeps them 15 minutes). One muted line, honest about
     the spread when airports were fetched at different times. A clock
     ahead of the server's would read negative; clamp at "just now". */
  const fresh = $("freshNote");
  const ages = data.airports_in_radius
    .filter((a) => a.fetched_at)
    .map((a) => Math.max(0, Math.floor((Date.now() - Date.parse(a.fetched_at)) / 60000)));
  if (ages.length && data.results.length) {
    const lo = Math.min(...ages), hi = Math.max(...ages);
    fresh.hidden = false;
    fresh.textContent = hi < 1 ? "prices checked just now"
      : lo === hi ? `prices checked ${hi} min ago`
      : lo === 0 ? `prices checked up to ${hi} min ago`
      : `prices checked ${lo} to ${hi} min ago`;
  } else {
    fresh.hidden = true;
  }

  if (!data.results.length) {
    if (destinationOnlyNote(data)) {
      // The destination was the only airport in reach: say exactly that —
      // under the heading, where the other notes live — not a generic empty.
      const dest = $("destNote");
      dest.textContent = destinationOnlyNote(data);
      dest.hidden = false;
      $("results").innerHTML = "";
    } else {
      $("results").innerHTML = `<div class="empty">No flights in range. Widen the radius, or relax a filter.</div>`;
    }
    return;
  }

  $("results").innerHTML = data.results
    .map((r, i) => {
      const f = r.flight;
      const ap = r.from_airport;
      const bars = ["cost", "time", "comfort", "directness"]
        .map(
          (k) => `
        <div class="r-bar">
          <label><span>${k}</span><span>${Math.round(r.breakdown[k] * 100)}</span></label>
          <div class="track"><div class="fill" style="width:${Math.round(r.breakdown[k] * 100)}%"></div></div>
        </div>`
        )
        .join("");
      /* Bag term. Bag wanted: exactly one per card — "?" when the airline
         didn't publish a price (tap for the explainer — no unexplained
         numbers, and never a silent free bag), the price when known, and
         "(bag included)" on the ticket when the fare carries it. Without
         that last one, 51 of 56 live cards looked as if the toggle did
         nothing. Bag not wanted: no term at all. */
      /* The party (two or more adults): the ticket and the bags are for
         everyone, parking and fuel for the one car — each said where the
         number is. One adult: exactly the card as it always was. */
      const n = r.cost.passengers || 1;
      const bagWord = n > 1 ? "bags" : "bag";
      let bag = "";
      if (includeBag) {
        bag = r.cost.bag_unknown
          ? ` + <span class="bag-unknown" data-tip="${esc(BAG_UNKNOWN_EXPLAINER)}" role="button" tabindex="0">bag ?</span>`
          : (r.cost.bag_eur > 0
            ? ` + ${bagWord} ${eur(r.cost.bag_eur)}`
            : ` <span class="bag-incl">(${bagWord} included)</span>`);
      }
      /* Under the headline: who the total is for and the average — labelled,
         never a per-person headline. With an unpriced bag the average is of
         the KNOWN cost, and says so right there. */
      const partyLine = n > 1
        ? `<div class="r-party"><span class="nb">for ${adultsLabel(n)}</span> · <span class="nb">avg ${eur(r.cost.per_person_eur)} per person</span>${r.cost.bag_unknown ? ` · <span class="nb">bags extra, price unknown</span>` : ""}</div>`
        : "";
      const legRow = (leg, label) => {
        const stops = leg.stops === 0 ? "direct" : `${leg.stops} stop via ${esc(leg.via.join(", "))}`;
        const day = leg.departure.slice(8, 10) + "/" + leg.departure.slice(5, 7);
        return `
        <div class="r-times">
          ${label ? `<span class="leg-label">${label}<br><span class="leg-date">${day}</span></span>` : ""}
          <span><span class="t">${fmtTime(leg.departure)}</span><br><span class="code">${esc(leg.origin)}</span></span>
          <span class="r-line">${fmtH(leg.duration_minutes)} · ${stops}</span>
          <span><span class="t">${fmtTime(leg.arrival)}</span><br><span class="code">${esc(leg.destination)}</span></span>
        </div>`;
      };
      const legsHtml = f.legs.length > 1
        ? legRow(f.legs[0], "OUT") + legRow(f.legs[1], "BACK")
        : legRow(f.legs[0], "");
      /* The hand-off: at most ONE link per card and the note that says what
         it does — both written by the server (app/handoff.py), which knows
         the airline, the party and the bag toggle this response was built
         with. The page only renders them: the label is plain text and the
         arrow is added here, once; it never says "book". A URL that is not
         http(s) renders nothing at all (the last check; the server already
         validated it). No hand-off for this airline: no link, no note. */
      const h = r.handoff;
      const handoff = h && safeHttpUrl(h.url)
        ? `<div class="r-handoff"><a class="handoff-link" href="${esc(safeHttpUrl(h.url))}" target="_blank" rel="noopener noreferrer">${esc(h.label)} ↗</a><span class="handoff-note">${esc(h.note)}</span></div>`
        : "";
      const why = i === 0 && data.results.length > 1 ? whyLine(r, data.results[1], weights) : "";
      return `
      <article class="result${i === 0 ? " best" : ""}" data-testid="result-card">
        ${i === 0 ? (r.cost.bag_unknown
          ? `<span class="best-tag provisional" data-tip="${esc(PROVISIONAL_EXPLAINER)}" role="button" tabindex="0">BEST OVERALL · PROVISIONAL</span>`
          : `<span class="best-tag">BEST OVERALL</span>`) : ""}
        <div class="r-top">
          <div>
            <div class="r-airline">${esc(f.airline_name)}</div>
            <div class="r-route">from ${esc(ap.airport.name)} <span class="mono">${esc(ap.airport.iata)}</span> · ${fmtH(ap.drive_minutes)} drive · <span class="comfort-badge" data-tip="${esc(RATING_EXPLAINER)}" role="button" tabindex="0">★ ${r.comfort.toFixed(1)}</span>${f.source ? ` · <span class="src-tag">${esc(f.source)}</span>` : ""}</div>
          </div>
          <div class="r-headline">
            <div class="r-score"><span class="num">${Math.round(r.score)}</span> <span class="of">/100</span></div>
            <div class="r-total">
              ${r.cost.bag_unknown
                ? `<span class="r-total-label provisional" data-tip="${esc(KNOWN_COST_EXPLAINER)}" role="button" tabindex="0">known cost</span>`
                : `<span class="r-total-label">true cost</span>`}
              <span class="r-total-num" data-testid="result-total">${eur(r.cost.total_eur)}</span>
            </div>
          </div>${partyLine}
        </div>
        ${why ? `<div class="why-line">${why}</div>` : ""}
        ${legsHtml}
        <div class="r-bars">${bars}</div>
        <div class="r-cost">
          ticket ${eur(r.cost.ticket_eur)}${n > 1 ? ` for ${n}` : ""}${bag} + parking ${eur(r.cost.parking_eur)} + fuel ${eur(r.cost.fuel_eur)}${n > 1 ? " (one car)" : ""}
          · ${f.legs.length > 1 ? "total travel" : "door-to-door"} <strong>${fmtH(r.door_to_door_minutes)}</strong>
        </div>
        ${handoff}
      </article>`;
    })
    .join("");
}

/* ---------- search ---------- */
let inFlight = null;
let quotaTimer = null;   // the quota note's countdown; cleared on every render

/* The pending state belongs to the LATEST search. Every search() takes the
   next searchSeq; after every await (success, failure, abort) and inside
   the 2.5 s timer, the first thing checked is whether that id is still the
   latest — if not, return without touching the DOM. An older request's
   completion, error, abort handling or timer must never clear a newer
   search's pending state or overwrite its results. */
let searchSeq = 0;
let stillTimer = null;   // the "Still searching" line; only the latest search owns one
/* The query key of the results ON SCREEN: null while the placeholder, an
   error block or nothing is showing. A search for the same key keeps the
   cards and dims them ("updating"); any other key — or no cards — replaces
   them with the placeholder ("searching"). Compared against what was last
   RENDERED, not last searched, so a filter toggled while a new destination
   is still pending keeps the placeholder rather than dimming nothing. */
let renderedKey = null;

const STILL_SEARCHING = "Still searching — flight-data limits can delay results.";

/* What makes a search a NEW query (placeholder) rather than a re-ranking of
   the same one (dimmed cards): destination, dates, location, radius — and
   the party, because other travellers means other fares, not the same
   fares re-ranked. Trip length, filters, weights and the bag/parking
   toggles only re-price or re-rank the same flights. */
const queryKey = (s) => [s.destination, s.date, s.returnDate || "", s.loc.lat, s.loc.lon, s.radius, s.adults].join("|");

/* "Stockholm" when the To field holds a picked airport ("Stockholm ·
   Stockholm Arlanda (ARN)") or the page default ("Stockholm Arlanda (ARN)");
   the bare code when that is all we have (a raw "CPH", or mid-typing). */
function destinationLabel(code) {
  const m = $("destination").value.trim().match(/^(.*?)\s*\(([A-Za-z]{3})\)$/);
  if (m && m[2].toUpperCase() === code) {
    const name = m[1].split("·")[0].trim();
    if (name) return name;
  }
  return code;
}

/* The one live region (role=status): the pending state and the outcome,
   never the result list itself — #results carries no aria-live. */
const announce = (text) => { $("searchStatus").textContent = text; };

function showPending(key, label) {
  const results = $("results");
  const old = $("stillNote");
  if (old) old.remove();                     // a previous pending line never carries over
  results.setAttribute("aria-busy", "true");
  const updating = renderedKey !== null && key === renderedKey;
  results.classList.toggle("updating", updating);
  if (updating) {
    $("resultsTitle").textContent = "Flights · updating…";
    announce("Updating results");
  } else {
    renderedKey = null;                      // the cards go: nothing on screen belongs to any query now
    results.innerHTML = `<div class="empty pending" id="pendingNote">Searching flights to ${esc(label)}…</div>`;
    $("resultsTitle").textContent = "Flights · searching…";
    announce(`Searching flights to ${label}`);
  }
}

/* 2.5 s in and still nothing: say so, without promising a number of
   seconds or claiming the allowance is resetting — the client knows
   neither. Under the placeholder, or above the dimmed cards (undimmed). */
function showStillSearching() {
  const line = document.createElement("p");
  line.className = "still-note";
  line.id = "stillNote";
  line.textContent = STILL_SEARCHING;
  const placeholder = $("pendingNote");
  if (placeholder) placeholder.appendChild(line); else $("results").prepend(line);
  announce(STILL_SEARCHING);
}

function settle(key) {
  const results = $("results");
  renderedKey = key;
  results.classList.remove("updating");
  results.setAttribute("aria-busy", "false");
}

/* The error block replaces the placeholder or the dimmed cards — stale
   cards are never restored silently. A failure (the server down, a 500)
   carries a retry; a validation message does not: retrying the same
   contradiction cannot succeed, the fields above need changing. */
function showErrorBlock(text, retry, announcement = text) {
  const results = $("results");
  renderedKey = null;
  results.classList.remove("updating");
  results.setAttribute("aria-busy", "false");
  $("resultsTitle").textContent = "Flights";
  results.innerHTML = `<div class="empty fail" id="searchError" role="alert">${esc(text)}${retry ? ' <button type="button" id="retryFailed">retry</button>' : ""}</div>`;
  if (retry) $("retryFailed").onclick = () => search();
  announce(announcement);
}
const showFailure = (reason) => showErrorBlock(`Search failed — ${reason}.`, true, `Search failed — ${reason}`);   // announced as before
const showValidation = (message) => showErrorBlock(message, false);

const RETURN_AFTER_DEPARTURE = "Return date must be after the departure date — adjust the dates above.";

/* A 422 explained. FastAPI's body is {"detail": <string | list of objects>};
   our handler sends the list form, each item with `msg` ("Value error,
   return_date must be after departure_date") and `loc` (["body", <field>]).
   The known contradiction gets the friendly sentence; anything else is
   quoted plainly, field first, Pydantic's "Value error, " prefix dropped. */
function explainValidation(detail) {
  const items = Array.isArray(detail) ? detail : (detail == null ? [] : [detail]);
  const lines = items.map((it) => {
    if (typeof it === "string") return it;
    const msg = String(it && it.msg || "").replace(/^Value error, /, "");
    const field = Array.isArray(it && it.loc) ? it.loc.filter((l) => l !== "body").join(".") : "";
    return field ? `${field}: ${msg}` : msg;
  }).filter(Boolean);
  if (lines.some((l) => l.includes("return_date must be after departure_date"))) return RETURN_AFTER_DEPARTURE;
  return `Please check the search fields — ${lines.join("; ") || "the request was not valid"}.`;
}

async function search() {
  /* A slider search still waiting out its 250 ms is superseded by this one:
     moving the radius and at once choosing a town is ONE search, not two. */
  debouncedSearch.cancel();
  /* No location, no flight search — here, not at the callers: the radius,
     the dates, the chips, the presets, Apply and the destination all end up
     in this function, and none of them may spend the supplier's quota on a
     trip from nowhere. Nothing is touched: no sequence number, no screen. */
  if (!currentLoc) return;
  const s = state();
  if (s.destination.length !== 3 || !s.date) return;
  const id = ++searchSeq;
  if (inFlight) inFlight.abort();
  inFlight = null;
  // A new search starts: guidance from the previous response must not
  // outlive it. Stopping the countdown alone would leave stale text visible.
  clearInterval(quotaTimer);
  quotaTimer = null;
  for (const n of ["quotaNote", "busyNote", "freshNote", "failNote", "destNote"]) { $(n).hidden = true; $(n).innerHTML = ""; }
  clearTimeout(stillTimer);                  // the previous search no longer owns the screen
  /* Dates that contradict each other never leave the browser: a return typed
     or picked on or before the departure is refused here, in plain words,
     before any request — the server's 422 (below) stays the backstop. */
  if (s.returnDate && s.returnDate <= s.date) {
    showValidation(RETURN_AFTER_DEPARTURE);
    return;
  }
  inFlight = new AbortController();
  adultsSearched = s.adults;                 // this search asks for the number shown: nothing left to apply
  savePrefs({ adults: s.adults });           // remembered when a search USES it — never on a bare + or −
  syncTravellers();
  const key = queryKey(s);
  showPending(key, destinationLabel(s.destination));
  stillTimer = setTimeout(() => { if (id === searchSeq) showStillSearching(); }, 2500);

  try {
    const res = await fetch("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: inFlight.signal,
      body: JSON.stringify({
        lat: s.loc.lat,
        lon: s.loc.lon,
        radius_minutes: s.radius,
        destination: s.destination,
        departure_date: s.date,
        return_date: s.returnDate,
        trip_days: s.tripDays,
        adults: s.adults,
        filters: s.filters,
        weights: s.weights,
      }),
    });
    if (id !== searchSeq) return;            // a newer search owns the screen
    if (res.status === 422) {                // the request was understood and refused: explain, don't "fail"
      let detail = null;
      try { detail = (await res.json()).detail; } catch { /* not JSON: the generic sentence */ }
      if (id !== searchSeq) return;
      clearTimeout(stillTimer);
      stillTimer = null;
      showValidation(explainValidation(detail));
      return;
    }
    if (!res.ok) throw new Error(`server error ${res.status}`);
    const data = await res.json();
    if (id !== searchSeq) return;
    clearTimeout(stillTimer);
    stillTimer = null;
    renderCoverage(data);
    renderBoard(data.airports_in_radius, data.airports_out_of_radius, data.skipped_destination);
    renderResults(data, s.weights, s.filters.include_bag);   // the weights and bag choice THIS response was built with
    settle(key);
    const n = data.results.length;
    const forParty = (data.adults || 1) > 1 ? ` for ${adultsLabel(data.adults)}` : "";   // the response's party, not the form's
    announce(n ? `${n} option${n === 1 ? "" : "s"}${forParty}`
             : destinationOnlyNote(data) || `No flights in range${forParty}`);
  } catch (e) {
    if (id !== searchSeq || e.name === "AbortError") return;   // a newer search owns the screen; the abort is its doing
    clearTimeout(stillTimer);
    stillTimer = null;
    showFailure(e instanceof TypeError ? "the server could not be reached" : e.message);
  }
}

const debounce = (fn, ms) => {
  let t;
  const run = () => { clearTimeout(t); t = setTimeout(fn, ms); };
  run.cancel = () => { clearTimeout(t); };
  return run;
};
const debouncedSearch = debounce(search, 250);

/* ---------- wiring ---------- */
function clearFilters() {
  ["fDirect", "fNoLcc"].forEach((id) => $(id).setAttribute("aria-pressed", "false"));
  $("fComfort").value = "";
  $("fDepart").value = "";
  $("fHomeBy").value = "";   // the return-leg filter is a filter too
  savePrefs({ direct: false, noLcc: false, minComfort: null });   // set here, not by the visitor's hand: no event fires
  search();
}

function resolveDestination() {
  const raw = $("destination").value.trim();
  // A "City (IATA)" selection carries its code in parentheses.
  const m = raw.match(/\(([A-Za-z]{3})\)\s*$/);
  if (m) return m[1].toUpperCase();
  // Raw 3-letter code typed directly still works.
  if (/^[A-Za-z]{3}$/.test(raw)) return raw.toUpperCase();
  return currentDest;   // mid-typing: keep the last valid choice
}

function initDestinationPicker() {
  const input = $("destination");
  const box = $("destSuggest");
  let items = [];
  let seq = 0;

  const hide = () => { box.hidden = true; box.innerHTML = ""; items = []; };

  const choose = (a) => {
    currentDest = a.iata;
    input.value = `${a.city} · ${a.name} (${a.iata})`;
    hide();
    search();
  };

  const show = (results) => {
    items = results;
    if (!results.length) { hide(); return; }
    box.innerHTML = results.map((a, i) =>
      `<button type="button" data-i="${i}">${esc(a.city)} · ${esc(a.name)} <span style="opacity:.55">(${esc(a.iata)})</span></button>`).join("");
    box.hidden = false;
    box.querySelectorAll("button").forEach((b) => {
      b.addEventListener("mousedown", (e) => { e.preventDefault(); choose(items[+b.dataset.i]); });
    });
  };

  const lookup = debounce(async () => {
    const q = input.value.trim();
    if (q.length < 2 || /\(.*\)/.test(q)) { hide(); return; }
    const mySeq = ++seq;
    try {
      const res = await fetch(`/api/airports?q=${encodeURIComponent(q)}`);
      if (!res.ok) { hide(); return; }
      const results = await res.json();
      if (mySeq === seq) show(results);
    } catch { hide(); }
  }, 250);

  input.addEventListener("input", lookup);
  input.addEventListener("focus", () => { input.select(); });
  input.addEventListener("blur", () => setTimeout(() => {
    hide();
    // Raw IATA typed and abandoned without picking: adopt it.
    const raw = input.value.trim();
    if (/^[A-Za-z]{3}$/.test(raw)) { currentDest = raw.toUpperCase(); search(); }
  }, 150));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (items.length) { choose(items[0]); }
      else {
        const raw = input.value.trim();
        if (/^[A-Za-z]{3}$/.test(raw)) { currentDest = raw.toUpperCase(); hide(); search(); }
      }
    }
    if (e.key === "Escape") hide();
  });

  /* Forget: a lookup still waiting out its debounce is cancelled, one whose
     answer is still out is disowned, and the list is closed — no
     suggestions may open under a field that has just been reset. */
  return {
    reset() {
      lookup.cancel();
      seq++;
      hide();
    },
  };
}

function initLocationPicker() {
  const input = $("location");
  const box = $("locSuggest");
  input.value = currentLoc ? currentLoc.name : "";

  let items = [];
  let seq = 0;

  const hide = () => { box.hidden = true; box.innerHTML = ""; items = []; };

  const show = (results) => {
    items = results;
    if (!results.length) { hide(); return; }
    box.innerHTML = results.map((r, i) =>
      `<button type="button" data-i="${i}">${esc(r.name)}</button>`).join("");
    box.hidden = false;
    box.querySelectorAll("button").forEach((b) => {
      b.addEventListener("mousedown", (e) => {   // mousedown: beats input blur
        e.preventDefault();
        choose(items[+b.dataset.i]);
      });
    });
  };

  /* The moment a location is adopted is the moment it is remembered —
     before the search it starts, whatever that search then does. What is
     stored passes the same rule as what is read back (validLocation): a
     display name over the limit is shortened and the coordinates kept; a
     location that still would not be accepted back is not stored at all
     (and an older stored one is dropped — it is no longer the origin).
     The note shows only if the browser really took it. */
  const adopt = (r) => {
    currentLoc = { name: fitLocationName(r.name), lat: r.lat, lon: r.lon };
    input.value = currentLoc.name;
    hide();
    if (!savePrefs({ location: validLocation(currentLoc) ? currentLoc : undefined })) $("rememberNote").hidden = true;
    search();
  };
  /* A town picked by hand: it also supersedes any "use my location" still
     on its way (locGen), whose answer must not replace this choice later. */
  const choose = (r) => {
    locGen++;
    $("geoBtn").textContent = "◎";
    adopt(r);
  };

  const lookup = debounce(async () => {
    const q = input.value.trim();
    if (q.length < 2) { hide(); return; }
    const mySeq = ++seq;
    try {
      const res = await fetch(`/api/geocode?q=${encodeURIComponent(q)}`);
      if (!res.ok) { hide(); return; }
      const results = await res.json();
      if (mySeq === seq) show(results);   // ignore out-of-order responses
    } catch { hide(); }
  }, 300);

  input.addEventListener("input", lookup);
  input.addEventListener("focus", () => { if (items.length) box.hidden = false; });
  input.addEventListener("blur", () => setTimeout(hide, 150));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && items.length) { e.preventDefault(); choose(items[0]); }
    if (e.key === "Escape") hide();
  });

  /* House rule: degrade honestly, never silently. The geo BUTTON obeys it
     too — browsers only share location on secure (https) pages, so on plain
     http over LAN (phone testing) the API is absent or auto-denied. A tap
     that does nothing looks broken; a note explains and offers the way out. */
  const geoNote = (msg) => {
    const n = $("geoNote");
    n.hidden = !msg;
    n.textContent = msg || "";
  };

  $("geoBtn").addEventListener("click", () => {
    geoNote("");
    if (!navigator.geolocation || !window.isSecureContext) {
      geoNote("Your browser only shares location on secure (https) pages — type your town instead.");
      return;
    }
    $("geoBtn").textContent = "…";
    const gen = ++locGen;                    // this attempt is now the latest; any older one is nobody's
    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        if (gen !== locGen) return;
        $("geoBtn").textContent = "◎";
        geoNote("");
        const lat = pos.coords.latitude, lon = pos.coords.longitude;
        // Reverse-geocode so the box shows WHERE the search is from — a real
        // place name the user can verify, not an opaque "My location".
        let name = `My location (${lat.toFixed(3)}, ${lon.toFixed(3)})`;
        try {
          const res = await fetch(`/api/reverse?lat=${lat}&lon=${lon}`);
          if (res.ok) {
            const r = await res.json();
            if (r && r.name) name = r.name;
          }
        } catch { /* fall back to coordinates */ }
        if (gen !== locGen) return;          // superseded while /api/reverse was out: no save, no search
        adopt({ name, lat, lon });
      },
      (err) => {
        if (gen !== locGen) return;
        $("geoBtn").textContent = "◎";
        geoNote(err && err.code === 1
          ? "Location permission was denied — allow it in your browser settings, or type your town."
          : "Couldn't get your location — type your town instead.");
      },
      // 15s + a 60s cache: a FIRST-ever fix often outlives 8s (permission
      // prompt + cold GPS), which sent real users to the amber note once
      // before working on retry. A minute-old position is fine — nobody's
      // drive time changes over 200 metres.
      { timeout: 15000, maximumAge: 60000 }
    );
  });

  /* "Try Amsterdam" (demo mode only — the button's row stays hidden unless
     the server says demo): the town comes from the server's offline table
     through the same /api/geocode the field uses, and is adopted like a
     town picked by hand — remembered, then searched. Like every location
     action it takes a locGen first, so the latest action wins. */
  $("tryDemoBtn").addEventListener("click", async () => {
    geoNote("");
    const gen = ++locGen;
    $("geoBtn").textContent = "◎";
    try {
      const res = await fetch("/api/geocode?q=Amsterdam");
      const results = res.ok ? await res.json() : [];
      if (gen !== locGen) return;
      if (!results.length) throw new Error("no sample town");
      adopt(results[0]);
    } catch {
      if (gen === locGen) geoNote("The sample search could not be started — type a town instead.");
    }
  });

  /* Forget: the field empties, and nothing this picker still has under way
     — a suggestion lookup, the geo button's dots, its note — outlives it. */
  return {
    reset() {
      lookup.cancel();
      seq++;
      hide();
      input.value = "";
      geoNote("");
      $("geoBtn").textContent = "◎";
    },
  };
}

/* ---------- tap-to-toggle tooltips ----------
   title="" tooltips only exist on hover, so phones never see them — the
   comfort explainer was invisible to every touch user (the mobile pass's
   biggest finding). One shared tooltip element, toggled by tapping any
   [data-tip] element, dismissed by tapping elsewhere or Escape. Works for
   mouse users too (click), so there's a single mechanism to maintain. */
function initTooltips() {
  const tip = document.createElement("div");
  tip.id = "tooltip";
  tip.className = "tooltip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  document.body.appendChild(tip);
  let anchor = null;

  /* The open explainer is announced with its trigger: aria-describedby on
     the anchor while the tip shows, removed when it hides or moves. */
  const describe = (el) => {
    if (anchor && anchor !== el) anchor.removeAttribute("aria-describedby");
    if (el) el.setAttribute("aria-describedby", tip.id);
    anchor = el;
  };

  const hide = () => { tip.hidden = true; describe(null); };

  const showFor = (el) => {
    describe(el);
    tip.textContent = el.dataset.tip;
    tip.hidden = false;               // must be visible before measuring
    const r = el.getBoundingClientRect();
    tip.style.maxWidth = Math.min(300, window.innerWidth - 24) + "px";
    tip.style.top = `${window.scrollY + r.bottom + 8}px`;
    let left = window.scrollX + r.left + r.width / 2 - tip.offsetWidth / 2;
    left = Math.max(12, Math.min(left, window.scrollX + window.innerWidth - tip.offsetWidth - 12));
    tip.style.left = `${left}px`;
  };

  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-tip]");
    if (el) {
      e.preventDefault();             // the info-dot lives inside a <label>
      anchor === el ? hide() : showFor(el);
    } else {
      hide();                         // any other tap dismisses
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hide();
    // Keyboard users: Enter/Space on a focused badge toggles it too.
    if ((e.key === "Enter" || e.key === " ") && e.target.dataset && e.target.dataset.tip) {
      e.preventDefault();
      e.target.click();
    }
  });
}

function init() {
  /* What this device remembers goes into the controls FIRST: before the
     location picker reads currentLoc, before any listener exists and before
     the first search() — so restoring fires nothing and searches nothing.
     (The chips' shipped state is noted first: Forget puts it back.) */
  const chipDefaults = Object.fromEntries(Object.keys(CHIP_PREFS).map((id) => [id, $(id).getAttribute("aria-pressed")]));
  prefs = readPrefs();
  if (prefs.radius !== undefined) $("radius").value = prefs.radius;
  if (prefs.tripDays !== undefined) $("tripDays").value = String(prefs.tripDays);
  if (prefs.minComfort !== undefined) $("fComfort").value = prefs.minComfort === null ? "" : String(prefs.minComfort);
  for (const [id, name] of Object.entries(CHIP_PREFS)) {
    if (prefs[name] !== undefined) $(id).setAttribute("aria-pressed", String(prefs[name]));
  }
  if (prefs.adults !== undefined) adultsShown = adultsSearched = prefs.adults;
  if (prefs.location) currentLoc = prefs.location;

  const locationPicker = initLocationPicker();
  const destinationPicker = initDestinationPicker();
  initTooltips();
  initBoardToggle();
  initDemo();

  const defaultDate = () => {
    const d = new Date();
    d.setDate(d.getDate() + 30);
    return d.toISOString().slice(0, 10);
  };
  $("date").value = defaultDate();
  syncDateEcho();   // the default date is set programmatically: no event fires
  ["date", "returnDate"].forEach((id) => {
    $(id).addEventListener("input", syncDateEcho);
    $(id).addEventListener("change", syncDateEcho);
  });

  $("adultsMinus").addEventListener("click", () => stepAdults(-1));   // the number only — no search
  $("adultsPlus").addEventListener("click", () => stepAdults(+1));
  $("adultsApply").addEventListener("click", search);                 // the same search() as every other trigger
  syncTravellers();

  const radius = $("radius");
  const syncRadius = () => {
    $("radiusOut").textContent = fmtReadout(+radius.value);
    const pct = ((radius.value - radius.min) / (radius.max - radius.min)) * 100;
    radius.style.setProperty("--fill", pct + "%");
  };
  radius.addEventListener("input", () => { syncRadius(); savePrefs({ radius: +radius.value }); debouncedSearch(); });
  syncRadius();

  ["fDirect", "fNoLcc", "fBag", "fParking"].forEach((id) => {
    $(id).addEventListener("click", () => {
      const b = $(id);
      b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") !== "true");
      savePrefs({ [CHIP_PREFS[id]]: b.getAttribute("aria-pressed") === "true" });
      search();
    });
  });
  $("tripDays").addEventListener("change", () => savePrefs({ tripDays: +$("tripDays").value }));
  $("fComfort").addEventListener("change", () => savePrefs({ minComfort: $("fComfort").value ? +$("fComfort").value : null }));
  const syncTripMode = () => {
    const rt = !!$("returnDate").value;
    const parking = $("fParking").getAttribute("aria-pressed") === "true";
    // Days dropdown: one-way AND parking on. Round trips use real dates;
    // parking off means no car to park in either mode.
    $("tripDaysField").hidden = rt || !parking;
    $("homeByChip").hidden = !rt;        // "home by" only makes sense with a return leg
    $("returnDate").min = $("date").value;
    syncDateEcho();                      // whatever the trip type shows or hides, the echoes follow
  };
  /* The return keeps its place after the departure. Setting .min alone is
     not enough: an existing value is never clamped, and iOS ignores min for
     it. So when the departure moves past the return, the return moves with
     it, keeping the trip length — computed from the OLD pair, remembered
     here because the change event fires after the field already holds the
     new value — in whole calendar days (dayNumber: Date.UTC, never local
     subtraction), at least one day. A return still after the new departure
     is left exactly as it is. */
  let lastDates = { dep: $("date").value, ret: $("returnDate").value };
  const rememberDates = () => { lastDates = { dep: $("date").value, ret: $("returnDate").value }; };
  const keepReturnAfterDeparture = () => {
    const dep = $("date").value, ret = $("returnDate").value;
    if (!dep || !ret || ret > dep) return;
    const oldGap = dayNumber(lastDates.ret) - dayNumber(lastDates.dep);
    const days = Number.isFinite(oldGap) && oldGap >= 1 ? oldGap : 1;
    $("returnDate").value = isoFromDayNumber(dayNumber(dep) + days);
  };
  // fParking toggles via the shared chip handler below; this extra listener
  // only keeps the days-dropdown visibility in sync with the toggle.
  $("fParking").addEventListener("click", () => setTimeout(syncTripMode, 0));
  $("returnDate").addEventListener("change", () => { syncTripMode(); rememberDates(); search(); });
  $("date").addEventListener("change", () => { keepReturnAfterDeparture(); syncTripMode(); rememberDates(); });   // then the search listener below
  syncTripMode();

  ["date", "tripDays", "fComfort", "fDepart", "fHomeBy"].forEach((id) =>
    $(id).addEventListener("change", search)
  );

  // Presets are the friendly layer over the sliders — same design as the
  // original scoring playground. "Best overall" is the agreed 50/30/10/20
  // default; dragging any slider marks the mix as Custom.
  const PRESETS = [
    { name: "Best overall", w: { wCost: 50, wTime: 30, wComfort: 10, wDirect: 20 } },
    { name: "Cheapest",     w: { wCost: 80, wTime: 10, wComfort: 5,  wDirect: 5  } },
    { name: "Fastest",      w: { wCost: 10, wTime: 70, wComfort: 5,  wDirect: 15 } },
    { name: "Most comfortable", w: { wCost: 15, wTime: 15, wComfort: 55, wDirect: 15 } },
  ];

  const presetRow = $("presetRow");
  presetRow.innerHTML = PRESETS.map((p, i) =>
    `<button type="button" class="preset-btn${i === 0 ? " on" : ""}" data-i="${i}">${p.name}</button>`
  ).join("");

  const markActivePreset = () => {
    const current = {};
    ["wCost", "wTime", "wComfort", "wDirect"].forEach((id) => current[id] = +$(id).value);
    presetRow.querySelectorAll(".preset-btn").forEach((b) => {
      const p = PRESETS[+b.dataset.i];
      const match = Object.keys(p.w).every((k) => p.w[k] === current[k]);
      b.classList.toggle("on", match);
    });
  };

  presetRow.querySelectorAll(".preset-btn").forEach((b) => {
    b.addEventListener("click", () => {
      const p = PRESETS[+b.dataset.i];
      Object.entries(p.w).forEach(([id, v]) => {
        $(id).value = v;
        $(id + "Out").textContent = v;
      });
      markActivePreset();
      search();
    });
  });

  $("weightsToggle").addEventListener("click", () => {
    const open = $("weightsPanel").hidden;
    $("weightsPanel").hidden = !open;
    $("weightsToggle").setAttribute("aria-expanded", String(open));
    $("weightsToggle").classList.toggle("open", open);
  });
  ["wCost", "wTime", "wComfort", "wDirect"].forEach((id) => {
    $(id).addEventListener("input", () => {
      $(id + "Out").textContent = $(id).value;
      markActivePreset();   // dragging away from a preset un-highlights it
      debouncedSearch();
    });
  });

  /* Every control back to what the page ships with — the HTML's own
     defaults (defaultValue / defaultSelected, never the current value: a
     browser restoring a form on reload changes values, not defaults). The
     remembered controls and the others alike: dates, destination, the two
     time filters, the ranking. The board's collapsed state has its own key
     and is not part of this. */
  const resetControls = () => {
    radius.value = radius.defaultValue;
    syncRadius();
    for (const id of ["tripDays", "fComfort", "fDepart", "fHomeBy"]) {
      const el = $(id);
      el.selectedIndex = Math.max(0, [...el.options].findIndex((o) => o.defaultSelected));
    }
    for (const [id, pressed] of Object.entries(chipDefaults)) $(id).setAttribute("aria-pressed", pressed);
    adultsShown = adultsSearched = ADULTS_MIN;
    syncTravellers();
    $("date").value = defaultDate();
    $("returnDate").value = "";
    rememberDates();
    $("destination").value = $("destination").defaultValue;
    currentDest = DEFAULT_DEST;
    ["wCost", "wTime", "wComfort", "wDirect"].forEach((id) => {
      $(id).value = $(id).defaultValue;
      $(id + "Out").textContent = $(id).value;
    });
    markActivePreset();
    syncTripMode();          // trip-length field, "home by" chip, the date echoes
  };

  /* Forget wins against work in progress. The stored object goes; then
     everything that could still write to the screen or to storage is cut
     off — the search under way (its sequence number, its request, its
     "still searching" timer), a quota countdown still ticking, a slider
     search waiting out its debounce, and the "use my location" answer
     that would otherwise save the forgotten place again and search from it
     — and only then is the page put back to a first visit. No reload, no
     confirmation. If the browser would not clear what it stored, the page
     is reset all the same and says so. */
  $("forgetBtn").addEventListener("click", () => {
    const cleared = clearStoredPrefs();
    searchSeq++;
    if (inFlight) inFlight.abort();
    inFlight = null;
    clearTimeout(stillTimer);
    stillTimer = null;
    clearInterval(quotaTimer);
    quotaTimer = null;
    debouncedSearch.cancel();
    locGen++;
    currentLoc = null;
    locationPicker.reset();
    destinationPicker.reset();
    resetControls();
    showFirstVisit();
    $("rememberNote").hidden = true;
    $("forgetFailNote").textContent = cleared ? "" : FORGET_FAILED;
    $("forgetFailNote").hidden = cleared;
    $("location").focus();
  });

  syncRememberLine();
  if (currentLoc) {
    $("rememberNote").hidden = false;   // a valid location came back from storage
    search();                           // a returning visit searches on load, as before
  } else {
    showFirstVisit();                   // a first visit does not search
    $("location").focus();
  }
}

init();
