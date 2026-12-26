FROM python:3.12-slim
WORKDIR /app

# Reassemble the original project ZIP from verified text chunks stored in GitHub.
COPY bundle/ /tmp/bundle/
RUN cat \
    /tmp/bundle/part-00.b64 \
    /tmp/bundle/assembled-part-01.b64 \
    /tmp/bundle/part-02.b64 \
    /tmp/bundle/part-03.b64 \
    /tmp/bundle/part-04.b64 \
    /tmp/bundle/part-05.b64 \
    /tmp/bundle/part-06.b64 \
    /tmp/bundle/assembled-part-07.b64 \
    /tmp/bundle/part-08.b64 \
    > /tmp/source.b64 \
    && base64 -d /tmp/source.b64 > /tmp/source.zip \
    && python -c "import zipfile; zipfile.ZipFile('/tmp/source.zip').extractall('/tmp/source')" \
    && cp -a /tmp/source/kroko_shop/. /app/ \
    && python -c 'from pathlib import Path; p=Path("/app/app/db.py"); s=p.read_text(); s=s.replace("from typing import Any", "from typing import Any"+chr(10)+"from contextlib import asynccontextmanager", 1); old="""    async def connect(self) -> aiosqlite.Connection:
        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("PRAGMA journal_mode = WAL")
        return db"""; new="""    @asynccontextmanager
    async def connect(self):
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("PRAGMA journal_mode = WAL")
            yield db"""; assert old in s, "original connect implementation not found"; s=s.replace(old,new,1); s=s.replace("async with await self.connect() as db:", "async with self.connect() as db:"); assert "async with await self.connect()" not in s; p.write_text(s); t=Path("/app/tests/test_database.py"); ts=t.read_text().replace("async with await self.db.connect() as conn:", "async with self.db.connect() as conn:"); t.write_text(ts)' \
    && python -m compileall -q /app/app /app/tests \
    && pip install --no-cache-dir -r /app/requirements.txt \
    && mkdir -p /data

ENV DATABASE_PATH=/data/krokogame.sqlite3
CMD ["python", "-m", "app.main"]
