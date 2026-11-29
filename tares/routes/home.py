"""The home screen's one read."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from .. import factory_home
from .. import read_sets as reads
from ..deps import Deps


def router(deps: Deps) -> APIRouter:
    r = APIRouter()
    store = deps.store

    @r.get("/api/home")
    @reads.route(reads.OPEN)
    async def home(request: Request):
        """One read for the home screen: each table it needs once, at the open projects (TR-1828)."""
        return await asyncio.to_thread(factory_home.build, store, deps.fx, request)

    return r
