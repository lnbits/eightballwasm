import {storageGet, storageSet, storageGetPaginated, createInvoicePublic, invoiceStatus, listUserWallets, randomId, now} from 'lnbits:extension/host'
import {listCurrencies as hostCurrencies, fiatToSats} from 'lnbits:extension/utils-currencies'
import {decodeInvoice} from 'lnbits:extension/utils-lightning'

export function createHost() {
  return {
    get(table, id) { const r = storageGet({table, id}); return r.dataJson ? JSON.parse(r.dataJson) : null; },
    set(table, row) { storageSet({table, dataJson:JSON.stringify(row)}); return row; },
    page(table, filters = {}, offset = 0, limit = 1000) {
      const r = storageGetPaginated({table, filtersJson:JSON.stringify(filters), search:'', searchFields:[], sortBy:'id', descending:false, limit, offset});
      return {rows:JSON.parse(r.rowsJson), total:Number(r.total)};
    },
    wallets() {
      return listUserWallets().wallets.filter(w =>
        w.receivingReady && ['lightning', 'lightning-shared'].includes(w.walletType));
    },
    currencies() { return ['sats', ...hostCurrencies().currencies.filter(x => x !== 'sat' && x !== 'sats')]; },
    fiat(amount, currency) { return Number(fiatToSats({amount, currency}).amountSat); },
    id() { return randomId({prefix:'r'}).id; },
    now() { return Number(now().timestamp); },
    invoiceStatus(paymentHash, sourceId) { return invoiceStatus({paymentHash, sourceId}); },
    invoice(sourceId, amount, memo, metadata) {
      // The WIT field takes hex, not the discovery string or its digest.
      const bytes = encodeURIComponent(metadata).replace(/%([0-9A-F]{2})|./g,
        (c, escaped) => escaped || c.charCodeAt(0).toString(16).padStart(2, '0'));
      const r = createInvoicePublic({sourceId, amount, currency:'sat', memo, extra:[], unhashedDescription:bytes});
      const parsed = decodeInvoice({bolt11:r.paymentRequest});
      if (!parsed.valid || parsed.paymentHash !== r.paymentHash) throw new Error('Invoice hash mismatch.');
      return {payment_hash:r.paymentHash, payment_request:r.paymentRequest, checking_id:r.checkingId,
        amount_msat:Number(parsed.amountMsat), expires_at:Number(parsed.expiresAt)};
    },
    
  };
}
