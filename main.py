import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

import jwt
from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict, Field
from pymongo import AsyncMongoClient

load_dotenv()

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
DB_NAME = os.getenv("DB_NAME", "api_testing_db")
SECRET_KEY = os.getenv("JWT_SECRET_KEY", "dev-secret-key-change-me")
ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))

password_hash = PasswordHash.recommended()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

# Cached client/db handles for warm serverless reuse
_client: Optional[AsyncMongoClient] = None
_db = None
_indexes_ready = False


async def get_db():
    global _client, _db, _indexes_ready
    if _client is None:
        _client = AsyncMongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        _db = _client[DB_NAME]
    if not _indexes_ready:
        await _db["users"].create_index("username", unique=True)
        _indexes_ready = True
    return _db


async def get_client() -> AsyncMongoClient:
    await get_db()
    assert _client is not None
    return _client


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _client, _db, _indexes_ready
    try:
        await get_db()
    except Exception:
        # Allow app boot so /health can report DB errors cleanly instead of crashing import
        pass
    yield
    if _client is not None:
        await _client.close()
        _client = None
        _db = None
        _indexes_ready = False


app = FastAPI(
    title="FastAPI MongoDB CRUD & JWT Test API",
    description="REST API with GET, POST, PUT, PATCH, DELETE and JWT Auth for API testing.",
    version="1.0.0",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Pydantic Models
# ---------------------------------------------------------------------------
class UserRegister(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=4)
    email: Optional[str] = None


class UserResponse(BaseModel):
    id: str
    username: str
    email: Optional[str] = None


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class ItemCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    price: float = Field(..., ge=0)
    in_stock: bool = True
    tags: list[str] = Field(default_factory=list)


class ItemReplace(ItemCreate):
    """Used for PUT (full replacement)."""


class ItemPatch(BaseModel):
    """Used for PATCH (partial update)."""
    title: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    price: Optional[float] = Field(None, ge=0)
    in_stock: Optional[bool] = None
    tags: Optional[list[str]] = None


class ItemResponse(ItemCreate):
    id: str
    owner: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Helpers & Auth Dependencies
# ---------------------------------------------------------------------------
def parse_object_id(item_id: str) -> ObjectId:
    try:
        return ObjectId(item_id)
    except InvalidId:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid ObjectId format: '{item_id}'",
        )


def serialize_item(doc: dict) -> dict:
    return {
        "id": str(doc["_id"]),
        "title": doc["title"],
        "description": doc.get("description"),
        "price": doc["price"],
        "in_stock": doc.get("in_stock", True),
        "tags": doc.get("tags", []),
        "owner": doc["owner"],
        "created_at": doc["created_at"],
        "updated_at": doc["updated_at"],
    }


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    database=Depends(get_db),
) -> dict:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: Optional[str] = payload.get("sub")
        if username is None:
            raise credentials_exception
    except jwt.InvalidTokenError:
        raise credentials_exception

    user = await database["users"].find_one({"username": username})
    if user is None:
        raise credentials_exception
    return user


# ---------------------------------------------------------------------------
# Health Check
# ---------------------------------------------------------------------------
@app.get("/health", tags=["Health"])
async def health_check(client: Annotated[AsyncMongoClient, Depends(get_client)]):
    await client.admin.command("ping")
    return {"status": "ok", "database": DB_NAME}


# ---------------------------------------------------------------------------
# Auth Endpoints
# ---------------------------------------------------------------------------
@app.post(
    "/auth/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Auth"],
)
async def register(user: UserRegister, database=Depends(get_db)):
    existing = await database["users"].find_one({"username": user.username})
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already registered",
        )
    doc = {
        "username": user.username,
        "email": user.email,
        "hashed_password": password_hash.hash(user.password),
        "created_at": datetime.now(timezone.utc),
    }
    result = await database["users"].insert_one(doc)
    return {
        "id": str(result.inserted_id),
        "username": user.username,
        "email": user.email,
    }


@app.post("/auth/login", response_model=Token, tags=["Auth"])
async def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    database=Depends(get_db),
):
    user = await database["users"].find_one({"username": form_data.username})
    if not user or not password_hash.verify(form_data.password, user["hashed_password"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token = create_access_token(data={"sub": user["username"]})
    return Token(access_token=access_token)


@app.get("/auth/me", response_model=UserResponse, tags=["Auth"])
async def read_users_me(current_user: Annotated[dict, Depends(get_current_user)]):
    return {
        "id": str(current_user["_id"]),
        "username": current_user["username"],
        "email": current_user.get("email"),
    }


# ---------------------------------------------------------------------------
# Items CRUD Endpoints (Protected by JWT)
# ---------------------------------------------------------------------------
@app.post(
    "/items",
    response_model=ItemResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Items"],
)
async def create_item(
    item: ItemCreate,
    current_user: Annotated[dict, Depends(get_current_user)],
    database=Depends(get_db),
):
    now = datetime.now(timezone.utc)
    doc = {
        **item.model_dump(),
        "owner": current_user["username"],
        "created_at": now,
        "updated_at": now,
    }
    result = await database["items"].insert_one(doc)
    doc["_id"] = result.inserted_id
    return serialize_item(doc)


@app.get("/items", response_model=list[ItemResponse], tags=["Items"])
async def list_items(
    current_user: Annotated[dict, Depends(get_current_user)],
    database=Depends(get_db),
    limit: int = Query(10, ge=1, le=100),
    skip: int = Query(0, ge=0),
    in_stock: Optional[bool] = None,
):
    query = {}
    if in_stock is not None:
        query["in_stock"] = in_stock

    cursor = database["items"].find(query).skip(skip).limit(limit)
    docs = await cursor.to_list(length=limit)
    return [serialize_item(d) for d in docs]


@app.get("/items/{item_id}", response_model=ItemResponse, tags=["Items"])
async def get_item(
    item_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
    database=Depends(get_db),
):
    oid = parse_object_id(item_id)
    doc = await database["items"].find_one({"_id": oid})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found",
        )
    return serialize_item(doc)


@app.put("/items/{item_id}", response_model=ItemResponse, tags=["Items"])
async def replace_item(
    item_id: str,
    item: ItemReplace,
    current_user: Annotated[dict, Depends(get_current_user)],
    database=Depends(get_db),
):
    """Full replacement of an item."""
    oid = parse_object_id(item_id)
    existing = await database["items"].find_one({"_id": oid})
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found",
        )
    if existing["owner"] != current_user["username"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to modify this item",
        )

    replacement = {
        **item.model_dump(),
        "owner": existing["owner"],
        "created_at": existing["created_at"],
        "updated_at": datetime.now(timezone.utc),
    }
    await database["items"].replace_one({"_id": oid}, replacement)
    replacement["_id"] = oid
    return serialize_item(replacement)


@app.patch("/items/{item_id}", response_model=ItemResponse, tags=["Items"])
async def update_item_partial(
    item_id: str,
    item: ItemPatch,
    current_user: Annotated[dict, Depends(get_current_user)],
    database=Depends(get_db),
):
    """Partial update of an item (only updates provided fields)."""
    oid = parse_object_id(item_id)
    existing = await database["items"].find_one({"_id": oid})
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found",
        )
    if existing["owner"] != current_user["username"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to modify this item",
        )

    updates = item.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided for update",
        )
    updates["updated_at"] = datetime.now(timezone.utc)

    await database["items"].update_one({"_id": oid}, {"$set": updates})
    updated = await database["items"].find_one({"_id": oid})
    return serialize_item(updated)


@app.delete(
    "/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Items"],
)
async def delete_item(
    item_id: str,
    current_user: Annotated[dict, Depends(get_current_user)],
    database=Depends(get_db),
):
    oid = parse_object_id(item_id)
    existing = await database["items"].find_one({"_id": oid})
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found",
        )
    if existing["owner"] != current_user["username"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to delete this item",
        )

    await database["items"].delete_one({"_id": oid})
    return None