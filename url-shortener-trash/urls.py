from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from fastapi.responses import RedirectResponse
import models
import database
import schemas
import helper

router = APIRouter()


@router.post("/shorten", response_model=schemas.URLInfo)
def shorten_url(url: schemas.URLCreate, db: Session = Depends(database.get_db)):
    """Create a short URL for the given original URL."""
    # Generate a unique short URL
    short_url = helper.generate_short_url()
    db_url = models.URL(short_url=short_url, original_url=url.original_url)
    db.add(db_url)
    db.commit()
    db.refresh(db_url)
    
    return db_url

@router.get("/{short_url}", response_model=schemas.URLInfo)
def redirect_to_url(short_url: str, db: Session = Depends(database.get_db)):
    """Redirect to the original URL based on the short URL."""
    db_url = db.query(models.URL).filter(models.URL.short_url == short_url).first()
    if not db_url:
        raise HTTPException(status_code=404, detail="URL not found")
    
    # Increment the click count
    db_url.clicks += 1
    db.commit()
    
    return RedirectResponse(url=db_url.original_url)