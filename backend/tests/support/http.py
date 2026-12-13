"""HTTP test helpers using an explicitly supplied database engine and routers."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from user.app.database import get_db


def make_client(engine, *routers):
    app = FastAPI()
    for router in routers:
        app.include_router(router)

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = database
    return TestClient(app)


def get_json(client, url, **kwargs):
    response = client.get(url, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()
