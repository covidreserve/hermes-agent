// Behavioral probe for the /kanban?task=<id> deep link: extracts readLinkedTaskId() and
// writeLinkedTaskId() from the shipped dashboard bundle (no build step, the bundle IS the
// source) and drives them against a stub window.location/history. Exits 0 and prints "PASS"
// when the id is read from the query, closing removes only the task param while keeping
// the router's history state, and opening writes the param.
// Run via: node kanban_task_link_probe.js <path-to-bundle>
const fs = require("fs");

const bundlePath = process.argv[2];
const src = fs.readFileSync(bundlePath, "utf8");

function extractFunction(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start === -1) { console.error(`${name} not found in bundle`); process.exit(1); }
  const bodyStart = src.indexOf("{", start);
  let depth = 0, end = bodyStart;
  for (; end < src.length; end++) {
    if (src[end] === "{") depth++;
    else if (src[end] === "}") { depth--; if (depth === 0) break; }
  }
  return src.slice(start, end + 1);
}

const constStart = src.indexOf("const TASK_URL_PARAM");
if (constStart === -1) { console.error("TASK_URL_PARAM not found in bundle"); process.exit(1); }
const constSrc = src.slice(constStart, src.indexOf(";", constStart) + 1);

function stubWindow(href, routerState) {
  const replaced = [];
  const win = {
    location: new URL(href),
    history: {
      state: routerState,
      replaceState(state, _title, url) {
        replaced.push({ state, url });
        win.location = new URL(url, win.location.href);
      },
    },
  };
  return { win, replaced };
}

function fail(message) { console.error(`FAIL: ${message}`); process.exit(1); }

let window;  // eslint-disable-line no-unused-vars -- read by the eval'd bundle functions
eval(constSrc + extractFunction("readLinkedTaskId") + extractFunction("writeLinkedTaskId"));

// Load with ?task=<id>: the id is what opens the drawer.
({ win: window } = stubWindow("http://dash.test/kanban?task=t_4e491ca4", null));
if (readLinkedTaskId() !== "t_4e491ca4") fail(`read ${readLinkedTaskId()} from ?task=t_4e491ca4`);

// Load without the param: no drawer.
({ win: window } = stubWindow("http://dash.test/kanban", null));
if (readLinkedTaskId() !== null) fail(`read ${readLinkedTaskId()} from a URL without ?task=`);

// Closing the drawer removes only task= and keeps the router's history state.
const routerState = { usr: null, key: "abc", idx: 3 };
let replaced;
({ win: window, replaced } = stubWindow("http://dash.test/kanban?board=ops&task=t_1#x", routerState));
writeLinkedTaskId(null);
if (replaced.length !== 1) fail(`close made ${replaced.length} replaceState calls`);
if (replaced[0].url !== "/kanban?board=ops#x") fail(`close wrote ${replaced[0].url}`);
if (replaced[0].state !== routerState) fail("close dropped the router's history state");

// Opening a card writes task=; re-writing the same id leaves history alone.
({ win: window, replaced } = stubWindow("http://dash.test/kanban", routerState));
writeLinkedTaskId("t_2");
writeLinkedTaskId("t_2");
if (replaced.length !== 1) fail(`open made ${replaced.length} replaceState calls`);
if (replaced[0].url !== "/kanban?task=t_2") fail(`open wrote ${replaced[0].url}`);

console.log("PASS");
