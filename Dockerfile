# regex has no prebuilt wheel for arm/v7, so the wheels are built where a compiler is
FROM python:3.11 AS wheels
COPY requirements.txt .
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

FROM python:3.11-slim
COPY --from=wheels /wheels /wheels
COPY requirements.txt .
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt && rm -rf /wheels

# settings live in /config, the same place as in itstoggle/plex_debrid
COPY . /

ENV TERM=xterm

CMD [ "python", "./main.py", "--config-dir", "config" ]
