FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Le stesse versioni di uv.lock, comprese le librerie indirette.
RUN pip install --no-cache-dir uv==0.14.0 \
    && uv export --frozen --no-dev --no-emit-project -q -o /tmp/librerie.txt \
    && uv pip install --system --no-cache -r /tmp/librerie.txt \
    && rm /tmp/librerie.txt
COPY buywise/ buywise/
# Alcuni editor salvano i file in 600, illeggibili per l'utente del container.
RUN chmod -R a+rX /app
# Dati personali su un volume, scrivibile da qualsiasi utente del container.
RUN mkdir -m 777 /dati
USER 1000
CMD ["python", "-m", "buywise.server"]
