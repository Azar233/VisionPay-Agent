from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.session import Base, get_db
from app.entity import db_models  # noqa: F401 - register all tables on Base.metadata
from main import app


@pytest.fixture(scope="session", autouse=True)
def test_sessions():
    """同一进程的 API 和夹具共用数据库，并发 pytest 进程各自隔离。"""
    with TemporaryDirectory(prefix="visionpay-tests-") as directory:
        path = Path(directory) / "test.db"
        engine = create_engine(f"sqlite:///{path.as_posix()}", connect_args={"check_same_thread": False})
        sessions = sessionmaker(bind=engine, autoflush=False)

        def override_get_db():
            with sessions() as db:
                yield db

        Base.metadata.create_all(bind=engine)
        app.dependency_overrides[get_db] = override_get_db
        try:
            yield sessions
        finally:
            app.dependency_overrides.pop(get_db, None)
            engine.dispose()


@pytest.fixture
def client():
    """提供 FastAPI 测试客户端"""
    return TestClient(app)


@pytest.fixture
def db_session(test_sessions):
    """提供独立的数据库会话"""
    session = test_sessions()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


# 解决多个测试用例数据冲突的清理夹具 (手册补充的排错方案)
@pytest.fixture(autouse=True)
def clean_database(db_session):
    """每个测试后清理数据"""
    yield
    db_session.rollback()
    for table in reversed(Base.metadata.sorted_tables):
        db_session.execute(table.delete())
    db_session.commit()
