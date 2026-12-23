import argparse
import asyncio
import datetime as dt
import json
import pathlib
import uuid

from sqlalchemy import delete

from walkie_api import worker
from walkie_api.clock import utcnow
from walkie_api.db.base import get_sessionmaker
from walkie_api.db.models import CatalogPlace, User, UserSettings
from walkie_api.integrations import osm
from walkie_api.security import open_session
from walkie_api.settings import get_protocol
from walkie_core.experiment.assign import ContextBranch, assign_branch


async def dev_token(branch: ContextBranch | None, internal: bool) -> str:
    """Тестовый пользователь с согласием и токен доступа к нему (для разработки и e2e)."""
    now = utcnow()
    user_id = uuid.uuid4()
    user = User(
        id=user_id,
        display_name="Dev",
        context_branch=branch or assign_branch(user_id, get_protocol().branch_salt),
        consent_version="dev",
        consent_at=now,
        is_internal=internal,
    )
    async with get_sessionmaker()() as db:
        db.add(user)
        await db.flush()
        db.add(UserSettings(user_id=user_id))
        session = await open_session(db, user_id, None)
        await db.commit()
    return session.access_token


async def load_catalog(snapshot: osm.Snapshot, ratings: dict[str, float] | None = None) -> int:
    """Снимок района заменяет весь каталог places целиком."""
    now = utcnow()
    rows = {
        place.id: CatalogPlace(
            id=place.id,
            lat=place.location.lat,
            lon=place.location.lon,
            core=place.model_dump(mode="json"),
            card={key: value for key, value in card._asdict().items() if value is not None},
            updated_at=now,
        )
        for place, card in osm.places(snapshot, ratings)
    }
    async with get_sessionmaker()() as db:
        await db.execute(delete(CatalogPlace))
        db.add_all(rows.values())
        await db.commit()
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(prog="walkie")
    commands = parser.add_subparsers(dest="command", required=True)
    token = commands.add_parser("dev-token", help="создать тестового пользователя и напечатать access token")
    token.add_argument("--branch", choices=[b.value for b in ContextBranch])
    token.add_argument("--external", action="store_true", help="без метки is_internal")
    worker_tick = commands.add_parser("worker-tick", help="один тик воркера; --now сдвигает часы для e2e")
    worker_tick.add_argument("--now", type=dt.datetime.fromisoformat)
    catalog = commands.add_parser(
        "load-catalog", help="загрузить снимок района из OSM (Overpass) или из сохраненного файла"
    )
    source = catalog.add_mutually_exclusive_group(required=True)
    source.add_argument("--bbox", help="south,west,north,east")
    source.add_argument("--file", type=pathlib.Path, help="ответ Overpass в JSON")
    catalog.add_argument("--save", type=pathlib.Path, help="сохранить ответ Overpass в файл")
    catalog.add_argument("--ratings", type=pathlib.Path, help="оценки курации {place_id: 0–5} в JSON")
    args = parser.parse_args()
    if args.command == "dev-token":
        branch = ContextBranch(args.branch) if args.branch else None
        print(asyncio.run(dev_token(branch, internal=not args.external)))
    if args.command == "worker-tick":
        print(json.dumps(asyncio.run(worker.tick(args.now or utcnow()))))
    if args.command == "load-catalog":
        raw = args.file.read_text() if args.file else osm.fetch(*(float(part) for part in args.bbox.split(",")))
        if args.save:
            args.save.write_text(raw)
        ratings = json.loads(args.ratings.read_text()) if args.ratings else None
        print(asyncio.run(load_catalog(osm.Snapshot.model_validate_json(raw), ratings)))


if __name__ == "__main__":
    main()
