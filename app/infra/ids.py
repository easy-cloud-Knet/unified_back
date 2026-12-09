from __future__ import annotations

import uuid

from ulid import ULID


class IdFactory:
    def new_vm_id(self) -> str:
        return str(uuid.uuid4())

    def new_user_id(self) -> str:
        return str(uuid.uuid4())

    def new_job_id(self) -> str:
        return str(ULID())
