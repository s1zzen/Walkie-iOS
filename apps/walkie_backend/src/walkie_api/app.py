from fastapi import FastAPI

from walkie_api.problems import install_problem_handlers
from walkie_api.routers import (
    auth,
    config,
    events,
    friends,
    geo,
    groups,
    leaderboard,
    me,
    notifications,
    profile,
    routes,
    sharing,
    walks,
    web,
)


def create_app() -> FastAPI:
    app = FastAPI(title="Walkie API", version="0.2.0", openapi_url="/openapi.json", docs_url=None, redoc_url=None)
    install_problem_handlers(app)
    app.include_router(auth.router)
    app.include_router(me.router)
    app.include_router(profile.router)
    app.include_router(routes.router)
    app.include_router(walks.router)
    app.include_router(sharing.router)
    app.include_router(sharing.public)
    app.include_router(friends.router)
    app.include_router(notifications.router)
    app.include_router(leaderboard.router)
    app.include_router(groups.router)
    app.include_router(geo.router)
    app.include_router(config.router)
    app.include_router(events.router)
    app.include_router(web.router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
