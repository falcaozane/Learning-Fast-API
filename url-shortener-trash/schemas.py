from pydantic import BaseModel

class URLBase(BaseModel):
    original_url: str
    
class URLCreate(URLBase):
    short_url: str

class URLInfo(BaseModel):
    short_url: str
    original_url: str
    clicks: int

    class Config:
        orm_mode = True