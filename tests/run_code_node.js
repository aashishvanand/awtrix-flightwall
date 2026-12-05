// Runs one n8n Code node's jsCode outside n8n, for tests.
// stdin: { code, nodes: { "<node name>": [json, ...] }, input: [json, ...], staticData: {} }
// stdout: { result, staticData } or { error }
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
const helpers = {
  // Code nodes that call out (Lookup Aircraft) see the network as down.
  httpRequest: async () => { throw Object.assign(new Error('offline in tests'), { httpCode: 'ECONNREFUSED' }); },
};

const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const fn = new AsyncFunction('$', '$input', '$getWorkflowStaticData', spec.code);
fn.call({ helpers }, $, $input, $getWorkflowStaticData)
  .then(result => process.stdout.write(JSON.stringify({ result, staticData })))
  .catch(e => process.stdout.write(JSON.stringify({ error: String((e && e.stack) || e) })));
