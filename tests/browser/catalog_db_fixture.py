"""Run the actual installed-plugin menus against a local PostgreSQL test driver.

Every socket is denied. SQL requests and the final synthetic report are the only
stdout protocol records; the harness in catalog_db.cjs runs a memory DB.
"""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import bot
from miniapp_server import Dashboard
from test_miniapp import dashboard


class LocalPool:
    async def command(self, mode, query, args):
        # The driver serves requests in order; one round trip per query.
        print(json.dumps({"mode":mode, "sql":query, "args":args},default=str),flush=True)
        data = json.loads(sys.stdin.readline())
        if "error" in data:
            raise RuntimeError(data["error"])
        if mode == "execute":
            return query.strip().split()[0].upper() + " " + str(data.get("affected",0))
        types = {f["name"]:f["dataTypeID"] for f in data.get("fields",[])}
        for row in data["rows"]:
            for k,v in row.items():
                if v is not None and types.get(k) in (114,3802):
                    row[k]=json.dumps(v,ensure_ascii=False)
                elif v is not None and types.get(k)==20:
                    row[k]=int(v)
                elif v is not None and types.get(k) in (1114,1184):
                    row[k]=datetime.fromisoformat(v)
        return data["rows"]

    async def execute(self, query, *args):
        return await self.command("execute",query,args)

    async def fetch(self, query, *args):
        return await self.command("fetch",query,args)

    async def fetchrow(self, query, *args):
        return next(iter(await self.fetch(query,*args)),None)


async def main():
    db=bot.Database("offline-fixture")
    with patch("bot.asyncpg.create_pool",new=AsyncMock(return_value=LocalPool())), \
         patch.object(db,"seed_official_plugins",new=AsyncMock()), \
         patch.object(db,"seed_official_playerok_plugins",new=AsyncMock()):
        await db.connect()
    await db.execute("INSERT INTO funpay_users(telegram_id) VALUES(13);"
                     "INSERT INTO marketplace_accounts(id,telegram_id,marketplace,label,external_id,proxy_enc,credential_enc)"
                     " VALUES(9,13,'funpay','Synthetic shop','8','fixture','fixture')")
    manager=bot.RuntimeManager(Mock(),db,bot.SecretBox("fixture"))
    manager.bot.me=AsyncMock(return_value=SimpleNamespace(username="SyntheticFixtureBot"))
    runtime=dashboard()[1]
    manager.runtimes[13]=runtime
    manager.funpay_account_runtimes[9]=runtime
    controls=Dashboard("test",db,manager).controls
    attempts=[]
    def offline(*_):
        attempts.append(True)
        raise OSError("network disabled in the local menu fixture")
    menu_sizes={}
    with tempfile.TemporaryDirectory(prefix="funpay-offline-menus-") as work, \
         patch.object(socket.socket,"connect",offline),patch.object(socket.socket,"connect_ex",offline):
        manager.plugins.root=Path(work)
        await manager.plugins.load_runtime(13,runtime)
        try:
            for spec in bot.READY_PLUGINS:
                await controls.manage(13,runtime,{"action":"install","uuid":spec.uuid})
                view=await controls.menu(13,runtime,{"tool":"plugin","uuid":spec.uuid})
                menu_sizes[spec.name]=sum(len(row) for block in view["blocks"] for row in block["rows"])
                assert menu_sizes[spec.name] > 0, f"No settings actions for {spec.name}"
                if spec.uuid == bot.TELEGRAM_CHANNEL_BOOST_PLUGIN_UUID:
                    # Preserve a pre-upgrade lot, its assignment and the other
                    # owner's untouched settings; opening a menu twice is safe.
                    await db.execute("""
                        INSERT INTO funpay_users(telegram_id) VALUES(14);
                        UPDATE telegram_channel_boost_settings SET lot_id='first',lot_title='Legacy',service_id=7 WHERE telegram_id=13;
                        INSERT INTO telegram_channel_boost_settings(telegram_id,lot_id,lot_title,service_id) VALUES(14,'second','Other',8);
                        INSERT INTO telegram_channel_boost_inventory(telegram_id,service_id,quantity,target_members) VALUES(13,7,1,1);
                        INSERT INTO telegram_channel_boost_jobs(telegram_id,order_id,chat_id,lot_title,target_members)
                        VALUES(13,'synthetic','fixture','Original',1);
                    """)
                    for _ in range(2):
                        await controls.menu(13,runtime,{"tool":"plugin","uuid":spec.uuid})
                    proof=await db.fetchrow("""
                        SELECT (SELECT COUNT(*) FROM telegram_channel_boost_lot_rules WHERE telegram_id=13) AS rules,
                               (SELECT lot_id FROM telegram_channel_boost_inventory WHERE telegram_id=13) AS inventory,
                               (SELECT lot_id FROM telegram_channel_boost_jobs WHERE telegram_id=13) AS job,
                               (SELECT lot_id FROM telegram_channel_boost_settings WHERE telegram_id=14) AS untouched
                    """)
                    assert proof == {"rules":1,"inventory":"first","job":"first","untouched":"second"},proof
        finally:
            await manager.plugins.stop_runtime(13)
        assert not attempts, "A menu tried to reach the network"
        manager.bot.send_message.assert_not_called()
        runtime.account.send_message.assert_not_called()
    print(json.dumps({"menus":menu_sizes}),flush=True)


if __name__ == "__main__":
    asyncio.run(main())
