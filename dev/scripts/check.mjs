import {readFileSync, existsSync} from 'node:fs';
const config=JSON.parse(readFileSync('config.json'));
const wit=readFileSync('wasm/lnbits-extension.wit','utf8');
for(const e of config.wasm.exports) if(!wit.includes(`export ${e.name}:`)) throw new Error(`Missing WIT export ${e.name}`);
for(const route of config.ui_routes) if(!existsSync(route.entrypoint)) throw new Error('Missing UI');
if(config.permissions.some(p=>p.id.startsWith('wallet.pay'))) throw new Error('Receive-only clone must not request spending');
console.log('Manifest, WIT, UI and receive-only permissions: OK');
const page = config.ui_routes.find(r => r.auth === 'public');
const manifest = config.api_routes.find(r => r.path === page.web_manifest);
if (manifest?.export !== 'eightball-manifest' || manifest.method !== 'GET' ||
    manifest.auth !== 'public' || manifest.ownerContext?.table !== 'sources')
  throw new Error('Expected an owner-bound public manifest route');
for (const size of [192, 512]) {
  const icon = readFileSync(`static/maskable_icon_x${size}.png`);
  if (icon.readUInt32BE(16) !== size || icon.readUInt32BE(20) !== size)
    throw new Error('Unexpected public icon size');
}
const recovery = config.api_routes.find(r => r.path === '/unsettled');
if (recovery?.method !== 'GET' || recovery.export !== 'list-unsettled' ||
    recovery.auth !== 'user' ||
    config.wasm.exports.find(e => e.name === recovery.export)?.visibility !== 'authenticated')
  throw new Error('Recovery candidates must be owner-only');
for (const name of ['create-payment', 'lnurl-callback', 'payment-status', 'handle-invoice-paid']) {
  if (config.wasm.exports.find(e => e.name === name)?.sync !== true)
    throw new Error(`Missing settlement serialization on ${name}`);
}
