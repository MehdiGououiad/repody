"""People repository: the names behind the subject ids Core records."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from repody_core.infra.models import Person
from repody_core.schemas.audit import PersonResponse

MAX_PEOPLE = 1000


class PeopleRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def remember_person(self, *, subject: str, account: str | None, name: str) -> None:
        """Record a caller's name, only when it is new or changed."""
        key = {"account_id": account or "", "subject": subject}
        known = await self._session.get(Person, key)
        if known is not None and known.name == name:
            return
        await self._session.execute(
            insert(Person)
            .values(**key, name=name)
            .on_conflict_do_update(
                index_elements=[Person.account_id, Person.subject], set_={"name": name}
            )
        )
        await self._session.commit()

    async def list_people(self, *, account: str | None) -> list[PersonResponse]:
        stmt = select(Person).order_by(Person.name, Person.subject).limit(MAX_PEOPLE)
        if account is not None:
            stmt = stmt.where(Person.account_id == account)
        return [
            PersonResponse(id=person.subject, name=person.name)
            for person in await self._session.scalars(stmt)
        ]
