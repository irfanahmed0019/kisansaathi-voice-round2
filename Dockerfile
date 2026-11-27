FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY adapter.py ledger_core.py rules_intent.py dashboard.html call_page.html ./
RUN useradd -m app && mkdir -p /data && chown app /data
USER app
EXPOSE 8090
CMD ["python", "adapter.py"]
