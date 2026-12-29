import os

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

url = make_url(os.getenv("DATABASE_URL", "postgresql://payflow:payflow@127.0.0.1:5432/payflow"))
engine = create_async_engine(url.set(drivername="postgresql+asyncpg"), pool_pre_ping=True)
Session = async_sessionmaker(engine, expire_on_commit=False)
