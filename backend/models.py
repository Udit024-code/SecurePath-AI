from sqlalchemy import Column, Integer, String
from database import Base

class URLItem(Base):
    __tablename__ = "urls"

    id = Column(Integer, primary_key=True, index=True)
    original_url = Column(String, nullable=False, index=True)  # indexed for the verdict cache lookup
    short_code = Column(String, unique=True, index=True, nullable=False)
    clicks = Column(Integer, default=0)
    
    # NEW AI SECURITY COLUMNS
    safety_status = Column(String, default="Safe")  # Safe, Suspicious, Dangerous
    safety_reason = Column(String, default="No threats detected")