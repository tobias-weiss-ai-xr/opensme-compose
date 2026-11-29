# openSME-tailored intercom API broker (BFF).
# Internal-only by default; no Traefik router in services/intercom-broker.yml.
FROM python:3.12-alpine

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

USER 1000:1000
EXPOSE 8080

CMD ["python", "app.py"]
