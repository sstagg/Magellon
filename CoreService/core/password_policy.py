"""The password rule, in one place. Every route that sets a password checks it
here; the page shows the rule's description and the error it returns."""
from typing import Optional

from fastapi import HTTPException

MIN_LENGTH = 8
DESCRIPTION = (f"At least {MIN_LENGTH} characters, with an uppercase letter, a lowercase letter, "
               "a number and a symbol")


def password_problem(password: str) -> Optional[str]:
    """Why this password isn't allowed, or None."""
    password = password or ""
    if len(password) < MIN_LENGTH:
        return f"Password must be at least {MIN_LENGTH} characters long"
    if not any(c.isupper() for c in password):
        return "Password must contain an uppercase letter"
    if not any(c.islower() for c in password):
        return "Password must contain a lowercase letter"
    if not any(c.isdigit() for c in password):
        return "Password must contain a number"
    if all(c.isalnum() for c in password):
        return "Password must contain a symbol (a character that isn't a letter or number)"
    return None


def check_password(password: str) -> None:
    """Raise 422 with the reason when the password isn't allowed."""
    problem = password_problem(password)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
