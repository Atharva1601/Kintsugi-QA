FROM python:3.12-slim

WORKDIR /srv

COPY demo_app/requirements.txt /srv/requirements.txt
RUN pip install --no-cache-dir -r /srv/requirements.txt

COPY demo_app /srv/demo_app

ENV PYTHONPATH=/srv
ENV APP_MODULE=demo_app.shop.app:app
ENV PORT=8000

CMD ["sh", "-c", "uvicorn ${APP_MODULE} --host 0.0.0.0 --port ${PORT}"]
