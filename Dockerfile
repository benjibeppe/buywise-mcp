FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py cart.py cart_bridge.py markets.py offers.py regions.py domains.toml ./
COPY connectors/ connectors/
USER 1000
CMD ["python", "server.py"]
