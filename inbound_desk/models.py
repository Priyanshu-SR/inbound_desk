"""Validated shapes at the HTTP boundary."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

ONE_LINE = r"^[^\x00-\x1f\x7f]*$"
NO_NULL = r"^[^\x00]*$"
LABEL = "[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL = rf"^[A-Za-z0-9_%+'-]+(?:\.[A-Za-z0-9_%+'-]+)*@(?:{LABEL}\.)+[A-Za-z]{{2,63}}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Lead(Strict):
    event_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=ONE_LINE)]
    email: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=254, pattern=EMAIL)]
    # The form sends "Self employed" when there is no company.
    company: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=ONE_LINE)]
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=NO_NULL)]


class SignIn(Strict):
    password: Annotated[str, StringConstraints(min_length=1, max_length=512)]


class Review(Strict):
    category: Literal["Job offer", "Paid project", "Networking", "Disqualified"]
    # The category on screen when I decided. A stale screen gets a conflict instead of an overwrite.
    expected_category: Literal["Job offer", "Paid project", "Networking", "Manual Review", "Disqualified"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500, pattern=NO_NULL)] = ""
