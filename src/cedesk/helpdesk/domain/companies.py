"""Pure validation rules for companies."""

NAME_MAX = 200
MAX_COMPANIES = 10_000
MAX_MEMBERS_PER_CALL = 100


class CompanyError(ValueError):
    pass


def tidy(raw: str) -> str:
    return " ".join(raw.split())[:NAME_MAX].strip()


def clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise CompanyError("Company name can't be blank.")
    if len(name) > NAME_MAX:
        raise CompanyError(f"Company name is at most {NAME_MAX} characters.")
    return name
