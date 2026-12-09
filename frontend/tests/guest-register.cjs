/* global __dirname */
// Render the real screen with synthetic queries; no network or guest documents.
const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const assert = require('node:assert/strict');
const ts = require('../node_modules/typescript'), React = require('../node_modules/react');
let values = [], index = 0, role = 'admin', queryOptions, downloads = [], links = [], messages = [];
const props = { property_id: 'property-one' };
const result = { property_name: 'Synthetic villa', stays: [{ id: 'booking-one', guest_name: 'Synthetic guest', check_in: '2026-12-01', check_out: '2026-12-04', guests: 2, available_ids: 1 }] };
const hooks = { ...React, useState: value => {
  const slot = index++;
  if (!(slot in values)) values[slot] = value;
  return [values[slot], next => { values[slot] = typeof next === 'function' ? next(values[slot]) : next; }];
} };
const mocks = {
  react: hooks, 'react-native': { Platform: { OS: 'web' }, View: 'View', ScrollView: 'ScrollView' },
  'expo-router': { useLocalSearchParams: () => props, useRouter: () => ({ push: url => links.push(url) }) },
  '@tanstack/react-query': { useQuery: options => { queryOptions = options; return options.enabled ? { data: result } : {}; } },
  '@/src/api': { api: { get: async path => { downloads.push(path); return result; } }, authenticatedBlob: async (path, timeout) => { downloads.push({ path, timeout }); return new Blob(['synthetic pdf']); } },
  '@/src/auth': { useAuth: () => ({ user: { role } }) },
  '@/src/ui': { ...Object.fromEntries(['Button','Card','ErrorState','Header','Loading','Txt'].map(n => [n,n])), useToast: () => message => messages.push(message) },
  '@/src/components/DateField': { DateField: 'DateField' },
  '@/src/format': { todayISO: () => '2026-12-09', fmtDate: x => x }, '@/src/theme': { spacing: {} },
};
const scope = { exports: {}, require: name => { assert(name in mocks, name); return mocks[name]; },
  URL: { createObjectURL: () => 'blob:synthetic', revokeObjectURL: () => {} }, Blob, setTimeout: () => 1,
  document: { createElement: () => ({ click() { downloads.push(this.download); } }) } };
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname,'../app/guest-records.tsx'),'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React, esModuleInterop: true }
}).outputText, scope);
function render() { index = 0; return scope.exports.default(); }
function nodes(tree) { const result=[]; function walk(node) { if (!node || typeof node !== 'object') return; result.push(node); React.Children.toArray(node.props?.children).forEach(walk); } walk(tree); return result; }
(async () => {
  for (role of ['owner','cleaner','supervisor']) {
    const tree = render(); assert.equal(queryOptions.enabled, false);
    assert(JSON.stringify(tree).includes('Admin access required'));
    assert(!nodes(tree).some(n => n.props?.title === 'Find stays'));
  }
  role = 'admin'; values = [];
  let tree = render(); assert.equal(queryOptions.enabled, false);
  nodes(tree).find(n=>n.props?.title==='Find stays').props.onPress();
  tree = render(); assert.equal(queryOptions.enabled, true);
  await queryOptions.queryFn();
  assert.equal(downloads.pop(), '/properties/property-one/guest-register?start=2026-12-01&end=2026-12-09');
  nodes(tree).find(n=>n.props?.title==='Download stays and IDs PDF').props.onPress();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(downloads[0].path, '/properties/property-one/guest-register.pdf?start=2026-12-01&end=2026-12-09');
  assert.equal(downloads[0].timeout, 120000); assert(downloads[1].endsWith('.pdf'));
  nodes(tree).find(n=>n.props?.title==='Open stay and IDs').props.onPress();
  assert.equal(links[0], '/guests?booking_id=booking-one');
  nodes(tree).find(n=>n.props?.testID==='guest-register-start').props.onChange('2026-12-02');
  tree = render(); await queryOptions.queryFn();
  assert(downloads.at(-1).includes('start=2026-12-01'), 'Unsaved date edits must not silently change the report range');
  assert.equal(messages.length, 0);
  console.log('PASS guest register: admin-only screen, date selection, stay review link, authenticated PDF download and consistent selected range');
})().catch(error => { console.error(error); process.exitCode = 1; });
