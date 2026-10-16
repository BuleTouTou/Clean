FROM housing-cleaner:v0.2.22-role-bulk-oss
COPY backend/app.py backend/core.py backend/mapping_jobs.py backend/unit_api.py backend/unit_service.py backend/review_memory.py backend/memory_models.py backend/memory_api.py /app/backend/
COPY backend/migrations/env.py /app/backend/migrations/env.py
COPY backend/migrations/versions/0008_review_memory.py /app/backend/migrations/versions/
COPY frontend/dist/ /app/frontend/dist/
