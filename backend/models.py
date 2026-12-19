from sqlalchemy import Boolean, Column, Integer, String, false
from database import Base

class URLItem(Base):
    __tablename__ = "urls"

    id = Column(Integer, primary_key=True, index=True)
    original_url = Column(String, nullable=False, index=True)  # indexed for the verdict cache lookup
    short_code = Column(String, unique=True, index=True, nullable=False)
    clicks = Column(Integer, default=0)
    hidden = Column(Boolean, nullable=False, default=False, server_default=false())
    
    # NEW AI SECURITY COLUMNS
    safety_status = Column(String, default="Safe")  # Safe, Suspicious, Dangerous
    safety_reason = Column(String, default="No threats detected")