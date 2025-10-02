import os
import uuid
from typing import Optional, List
import boto3
from fastapi import FastAPI, File, Form, UploadFile, HTTPException, Header
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field, EmailStr, validator
from pydantic_settings import BaseSettings
import re


class Settings(BaseSettings):
    aws_access_key_id: str
    aws_secret_access_key: str
    aws_region: str
    s3_bucket_name: str
    mongo_url: str
    admin_passcode: str = "changeme"
    admin_token: str = "devtoken"

    class Config:
        env_file = ".env"


settings = Settings()
app = FastAPI()

# CORS configuration to allow frontend to access the API during development and deployment
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

client = AsyncIOMotorClient(settings.mongo_url)
db = client.get_database("fastapi_s3_mongo")
image_collection = db.get_collection("images")
message_collection = db.get_collection("messages")
users_collection = db.get_collection("users")

s3_client = boto3.client(
    "s3",
    aws_access_key_id=settings.aws_access_key_id,
    aws_secret_access_key=settings.aws_secret_access_key,
    region_name=settings.aws_region,
)

class LeaveMessage(BaseModel):
    name: str
    message: str
    email: Optional[EmailStr] = None


class AdminLogin(BaseModel):
    passcode: str


class RSVPCreate(BaseModel):
    name: str
    status: int
    count: Optional[int] = None
    message: Optional[str] = None


def validate_email_format(email: str) -> bool:
    email_pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    return re.match(email_pattern, email) is not None


@app.post("/upload-img/")
async def upload_img(
    name: str = Form(...),
    email: Optional[str] = Form(None),
    upload_image: UploadFile = File(...),
    message: Optional[str] = Form(None),
):

    if email and not validate_email_format(email):
        raise HTTPException(status_code=400, detail="Invalid email format")

    file_extension = os.path.splitext(upload_image.filename)[1]
    s3_key = f"images/{uuid.uuid4()}{file_extension}"

    try:
        s3_client.upload_fileobj(
            upload_image.file, settings.s3_bucket_name, s3_key
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload to S3: {e}")

    document_id = str(uuid.uuid4())

    image_data = {
        "_id": document_id,
        "name": name,
        "email": email,
        "message": message,
        "s3_key": s3_key,
    }
    await image_collection.insert_one(image_data)

    return {
        "message": "Image uploaded successfully!",
        "id": document_id,
        "s3_key": s3_key
    }


@app.post("/leave-message/")
async def leave_message(leave_message_data: LeaveMessage):
    document_id = str(uuid.uuid4())
 
    message_data = leave_message_data.model_dump()
    message_data["_id"] = document_id
    
    await message_collection.insert_one(message_data)

    return {"message": "Message left successfully!", "id": document_id}


@app.get("/get-img-url/{s3_key:path}")
async def get_img_url(s3_key: str):
    try:
        url = s3_client.generate_presigned_url(
            'get_object',
            Params={'Bucket': settings.s3_bucket_name, 'Key': s3_key},
            ExpiresIn=3600
        )
        return {"url": url}
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Image not found or error generating URL: {e}")


@app.get("/")
def read_root():
    return {"message": "Welcome to the FastAPI S3 and MongoDB integration example!"}


def _require_admin(authorization: Optional[str] = Header(default=None)) -> None:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated")
    token = authorization.split(" ", 1)[1]
    if token != settings.admin_token:
        raise HTTPException(status_code=403, detail="Invalid token")


@app.post("/admin/login")
async def admin_login(payload: AdminLogin):
    if payload.passcode != settings.admin_passcode:
        raise HTTPException(status_code=401, detail="Invalid passcode")
    return {"access_token": settings.admin_token, "token_type": "bearer"}


@app.post("/users/")
async def create_user(rsvp: RSVPCreate):
    document_id = str(uuid.uuid4())
    doc = {
        "_id": document_id,
        "name": rsvp.name,
        "status": rsvp.status,
        "count": rsvp.count,
        "message": rsvp.message,
    }
    await users_collection.insert_one(doc)
    return {"inserted_id": document_id, "user": rsvp.model_dump()}


@app.get("/users/")
async def list_users(authorization: Optional[str] = Header(default=None)):
    _require_admin(authorization)
    cursor = users_collection.find({}, {"_id": 1, "name": 1, "status": 1, "count": 1, "message": 1})
    users = []
    async for item in cursor:
        users.append({
            "id": item.get("_id"),
            "name": item.get("name"),
            "status": item.get("status"),
            "count": item.get("count"),
            "message": item.get("message"),
        })
    return users