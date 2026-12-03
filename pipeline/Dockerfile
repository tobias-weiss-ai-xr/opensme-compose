# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
# pipeline — revenue-loop store (leads/contacts/opportunities) behind the
# API broker. Version tag is release-pinned (issue #41: no rebuild-in-place).
FROM python:3.15-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY validate.py rubric.json app.py .

USER 1000:1000
EXPOSE 8091
CMD ["python", "app.py"]
