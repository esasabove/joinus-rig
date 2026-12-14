FROM python:3.12-slim
WORKDIR /app
COPY simulation/ simulation/
COPY rig/ rig/
EXPOSE 8765
CMD ["sh", "-c", "python3 rig/server.py --host 0.0.0.0 --port ${PORT:-8765}"]
