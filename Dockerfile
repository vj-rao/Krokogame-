FROM python:3.12-slim
WORKDIR /app
COPY kroko_shop_mvp_0_1.zip /tmp/kroko_shop_mvp_0_1.zip
RUN python -c "import zipfile; zipfile.ZipFile('/tmp/kroko_shop_mvp_0_1.zip').extractall('/tmp/source')" \
    && cp -a /tmp/source/kroko_shop/. /app/ \
    && pip install --no-cache-dir -r /app/requirements.txt \
    && mkdir -p /data
ENV DATABASE_PATH=/data/kroko_shop.sqlite3
CMD ["python", "-m", "app.main"]
