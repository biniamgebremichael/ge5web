# 1. Build slim DB-free image with Cloud Build and push to Artifact Registry
gcloud builds submit --project=lomitec --tag=us-central1-docker.pkg.dev/lomitec/geezexperience-customer-api/geez-customer-api:latest .

# 2. Deploy the new image to Cloud Run (preserves existing RECAPTCHA_* and SESSION_SECRET env vars)
gcloud run deploy geez-customer-api \
  --project=lomitec \
  --region=us-central1 \
  --allow-unauthenticated \
  --memory=1Gi \
  --cpu-boost \
  --update-env-vars="USE_SQLITE=true,SQLITE_DB_PATH=/tmp/dictionary.db,GCS_DB_URI=gs://geezexperience/web_db/dictionary.db" \
  --image=us-central1-docker.pkg.dev/lomitec/geezexperience-customer-api/geez-customer-api:latest
