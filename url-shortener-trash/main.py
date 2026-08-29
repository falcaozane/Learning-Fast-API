from fastapi import FastAPI
import models
import database
import urls

app = FastAPI()

# create the database tables
models.Base.metadata.create_all(bind=database.engine)

app.include_router(urls.router, prefix="/url", tags=["URL Shortener"])

@app.get("/")
async def home():
    return {"message": "Welcome to the URL Shortener API!"}