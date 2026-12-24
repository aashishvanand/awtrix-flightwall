// Runs one n8n Code node's jsCode outside n8n, for tests.
// stdin: { code, nodes: { "<node name>": [json, ...] }, input: [json, ...], staticData: {}, http: {}, prev: "<node name>" }
// stdout: { result, staticData, requests } or { error }
const fs = require('fs');

const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
const items = name => {
  if (!(name in spec.nodes)) throw new Error(`test gave no output for node '${name}'`);
  return spec.nodes[name].map(json => ({ json }));
};
const $ = name => ({
  first: () => items(name)[0],
  last: () => items(name).slice(-1)[0],
  all: () => items(name),
  get item() { return items(name)[0]; },
});
const input = (spec.input || []).map(json => ({ json }));
const $input = { first: () => input[0], all: () => input };
const staticData = spec.staticData || {};
const $getWorkflowStaticData = () => staticData;
// spec.http: { "<url>": { status, body } } answers those URLs (status >= 400
// throws like n8n's helper does); every other request sees the network down.
// Each requested URL is recorded in the output's `requests`.
const requests = [];
const helpers = {
  httpRequest: async opts => {
    requests.push(opts.url);
    const hit = spec.http && spec.http[opts.url];
    if (!hit) throw Object.assign(new Error('offline in tests'), { httpCode: 'ECONNREFUSED' });
    if (hit.status >= 400) throw Object.assign(new Error(`HTTP ${hit.status}`), { httpCode: String(hit.status) });
    return hit.body;
  },
};

const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const fn = new AsyncFunction('$', '$input', '$getWorkflowStaticData', '$prevNode', spec.code);
fn.call({ helpers }, $, $input, $getWorkflowStaticData, { name: spec.prev })
  .then(result => process.stdout.write(JSON.stringify({ result, staticData, requests })))
  .catch(e => process.stdout.write(JSON.stringify({ error: String((e && e.stack) || e) })));
