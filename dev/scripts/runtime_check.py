"""Compiled component checks with the LNbits host and isolated SQLite storage."""

import asyncio
import json
import os
import sys
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(os.environ.get("LNBITS_CORE_PATH") or Path(__file__).resolve().parents[5])
EXT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TEMP = TemporaryDirectory(prefix="lnbits-clone-runtime-")
os.environ["DEBUG"] = "false"
os.environ["LNBITS_DATA_FOLDER"] = TEMP.name
os.environ["LNBITS_DATABASE_URL"] = ""
os.environ["LNBITS_BACKEND_WALLET_CLASS"] = "FakeWallet"
os.environ["LNBITS_WASM_EXTENSIONS_PATH"] = str(EXT.parent)


async def main():
    # Initialize the test environment before importing LNbits settings.
    from bolt11 import decode
    from fastapi import Request
    from lnbits.core.models.wallets import Wallet
    from lnbits.core.services.extensions import wasm_runtime_limit_defaults
    from lnbits.core.wasm_ext.api.host import ExtensionHostAPI
    from lnbits.core.wasm_ext.routes.manifest import _manifest_endpoint
    from lnbits.core.wasm_ext.routes.open_api import wasm_extension_api_openapi_metadata
    from lnbits.core.wasm_ext.storage.crud import _run_storage_migration
    from lnbits.core.wasm_ext.wasm.invoke import _invoke_wasm_extension_export_sync
    from lnbits.core.wasm_ext.wasm.loader import load_wasm_extension
    from lnbits.db import Database
    from lnbits.helpers import sha256s
    from lnbits.settings import settings
    from lnbits.wallets.fake import FakeWallet

    settings.lnbits_data_folder = TEMP.name
    settings.lnbits_database_url = None
    settings.lnbits_wasm_extensions_path = str(EXT.parent)
    extension = load_wasm_extension("eightballwasm", EXT)
    async with Database(f"ext_{extension.id}").connect() as conn:
        await _run_storage_migration(conn, EXT / "storage/migrations/0001_initial.json")
    wallet = Wallet(
        id="wallet-1", user="alice", name="Wallet", adminkey="unused", inkey="unused"
    )
    fake = FakeWallet()
    created = []

    async def create_payment(wallet_id, data, **kwargs):
        invoice = await fake.create_invoice(
            int(data.amount),
            memo=data.memo,
            unhashed_description=(
                bytes.fromhex(data.unhashed_description)
                if data.unhashed_description
                else None
            ),
        )
        created.append((invoice, data, kwargs["extension_context"]))
        return SimpleNamespace(
            payment_hash=invoice.checking_id,
            checking_id=invoice.checking_id,
            payment_request=invoice.payment_request,
            bolt11=invoice.payment_request,
        )

    limits = wasm_runtime_limit_defaults()
    loop = asyncio.get_running_loop()

    async def call(name, data=None, owner="alice", public=False, permissions=None):
        api = ExtensionHostAPI(
            extension.id,
            permissions if permissions is not None else extension.config.permissions,
            user_id=None if public else owner,
            context="event" if public else "user",
            owner_id=sha256s(owner),
        )
        return await asyncio.to_thread(
            _invoke_wasm_extension_export_sync,
            extension,
            name,
            data or {},
            api,
            loop,
            "clone-check",
            limits,
        )

    def value(response):
        if response.get("ok") is False:
            raise RuntimeError(response)
        return response.get("data", response)

    with ExitStack() as stack:
        stack.enter_context(
            patch("lnbits.core.crud.wallets.get_wallet", AsyncMock(return_value=wallet))
        )
        stack.enter_context(
            patch(
                "lnbits.core.crud.wallets.get_wallets", AsyncMock(return_value=[wallet])
            )
        )
        stack.enter_context(
            patch(
                "lnbits.core.services.payments.create_payment_request",
                side_effect=create_payment,
            )
        )
        # Use actual host permissions, SQLite storage and WIT transport.
        data = {
            "wallet": wallet.id,
            "name": "Fortune ⚡",
            "description": "Ask",
            "wordlist": "Yes\nNo",
            "lnurlpayamount": 10,
            "base_url": "https://example.com",
        }
        source = value(await call("create-source", data))
        assert value(await call("list-sources"))["total"] == 1
        assert value(await call("list-sources", owner="bob"))["total"] == 0
        assert (await call("delete-source", {"id": source["id"]}, owner="bob"))[
            "ok"
        ] is False
        public = value(await call("get-public", {"id": source["id"]}, public=True))
        assert (
            "wallet" not in public
            and "wordlist" not in public
            and "webhook" not in public
        )
        req = {"id": source["id"]}

        async def manifest_source(request):
            return await call("eightball-manifest", request.path_params, public=True)

        page = f"/{extension.id}/{source['id']}"
        manifest_request = Request(
            {
                "type": "http",
                "path": f"/ext-manifest{page}",
                "path_params": req,
                "query_string": b"",
            }
        )
        response = await _manifest_endpoint(extension.id, manifest_source)(
            manifest_request
        )
        assert response.media_type == "application/manifest+json"
        manifest = json.loads(response.body)
        assert manifest["name"] == data["name"]
        assert manifest["id"] == f"/ext{page}"
        assert manifest["start_url"] == manifest["scope"] == f"/ext{page}/"
        assert {i["sizes"] for i in manifest["icons"]} == {"192x192", "512x512"}
        for icon in manifest["icons"]:
            assert icon["type"] == "image/png"
            assert icon["src"].startswith(f"/ext-assets/{extension.id}/")
            assert (EXT / "static" / Path(icon["src"]).name).is_file()
        for route in extension.config.api_routes:
            metadata = wasm_extension_api_openapi_metadata(
                extension, route, route.method
            )
            local = (metadata.openapi_extra or {}).get("x-lnbits-local-lnurl")
            assert bool(local) == (route.export in ("lnurl-pay", "lnurl-callback"))
        result = value(await call("create-payment", req, public=True))
        invoice, invoice_data, binding = created[-1]
        lnurl = value(await call("lnurl-pay", req, public=True))
        assert (
            decode(invoice.payment_request).description_hash
            == sha256(lnurl["metadata"].encode()).hexdigest()
        )
        event = {
            "extension": extension.id,
            "status": "success",
            "pending": False,
            "paymentHash": result["payment_hash"],
            "walletId": wallet.id,
            "amount": int(decode(invoice.payment_request).amount_msat),
            "extra": invoice_data.extra,
            "payment": {"extension_context": binding.model_dump(mode="json")},
        }
        settled = SimpleNamespace(
            is_in=True,
            payment_hash=result["payment_hash"],
            extension=extension.id,
            wallet_id=wallet.id,
            extension_context=binding,
            amount=event["amount"],
            success=False,
            pending=True,
            failed=False,
        )
        with patch(
            "lnbits.core.crud.payments.get_standalone_payment",
            AsyncMock(return_value=settled),
        ):
            request = {"attempt": result["attempt"]}
            assert value(await call("payment-status", request, public=True)) == {
                "paid": False
            }
            settled.success, settled.pending = True, False
            recovered = value(await call("payment-status", request, public=True))
            assert (
                recovered["paid"] and recovered["word"] in data["wordlist"].splitlines()
            )
        value(await call("handle-invoice-paid", event, public=True))
        value(await call("handle-invoice-paid", event, public=True))
        assert value(await call("list-records"))["total"] == 1
        assert value(await call("payment-status", request, public=True)) == recovered
        callback = value(
            await call("lnurl-callback", dict(req, amount="10000"), public=True)
        )
        assert (
            decode(callback["pr"]).description_hash
            == sha256(lnurl["metadata"].encode()).hexdigest()
        )
        invoice, invoice_data, binding = created[-1]
        assert "attempt" not in callback
        assert value(await call("list-unsettled", owner="bob")) == {
            "attempts": [],
            "next": None,
        }
        page = value(await call("list-unsettled", {"offset": "0"}))
        assert page == {"attempts": [binding.source_id], "next": None}
        settled.payment_hash, settled.extension_context = invoice.checking_id, binding
        with patch(
            "lnbits.core.crud.payments.get_standalone_payment",
            AsyncMock(return_value=settled),
        ):
            request = {"attempt": page["attempts"][0]}
            result = value(await call("payment-status", request, public=True))
            assert result == {
                "paid": True,
                "word": callback["successAction"]["message"],
            }
        event.update(
            paymentHash=invoice.checking_id,
            extra=invoice_data.extra,
            payment={"extension_context": binding.model_dump(mode="json")},
        )
        value(await call("handle-invoice-paid", event, public=True))
        assert value(await call("list-records"))["total"] == 2
        assert value(await call("list-unsettled")) == {"attempts": [], "next": None}

        async def wrong_hash(*args, **kwargs):
            payment = await create_payment(*args, **kwargs)
            payment.payment_hash = "f" * 64
            return payment

        with patch(
            "lnbits.core.services.payments.create_payment_request",
            side_effect=wrong_hash,
        ):
            rejected = await call(
                "lnurl-callback", dict(req, amount="10000"), public=True
            )
            assert rejected["status"] == "ERROR" and "pr" not in rejected
        assert value(await call("list-unsettled")) == {"attempts": [], "next": None}
        try:
            response = await call("list-sources", permissions=[])
            assert response.get("ok") is False
        except PermissionError:
            pass
        print(
            f"{extension.id} compiled component, SQLite schema, host permissions, "
            "two-owner isolation, PWA, LNURL payment, recovery and replay OK"
        )
    await fake.cleanup()


try:
    asyncio.run(main())
finally:
    TEMP.cleanup()
