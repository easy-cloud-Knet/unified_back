from __future__ import annotations

from sqlalchemy import select

from app.db.models_core import InstanceType, InstInfo, InstLoc, OsImage, SubnetRow
from app.repositories.base import Repository


class CatalogRepository(Repository):
    """core_base의 InstanceType / os (읽기 전용)."""

    def instance_type(self, type_id: int) -> InstanceType | None:
        return self._s.get(InstanceType, type_id)

    def os_image(self, os_id: int) -> OsImage | None:
        return self._s.get(OsImage, os_id)

    def instance_types(self) -> list[InstanceType]:
        return list(self._s.scalars(select(InstanceType).order_by(InstanceType.id)))

    def os_images(self) -> list[OsImage]:
        return list(self._s.scalars(select(OsImage).order_by(OsImage.id)))


class InstanceRepository(Repository):
    """core_base의 inst_info / inst_loc (Control VMRepository 대체)."""

    def get(self, uuid: str) -> InstInfo | None:
        return self._s.get(InstInfo, uuid)

    def upsert(self, uuid: str, ip: str, guac_pass: str, mem: int, vcpu: int, disk: int, core_idx: int) -> None:
        info = self._s.get(InstInfo, uuid) or InstInfo(uuid=uuid)
        info.inst_ip, info.guac_pass = ip, guac_pass
        info.inst_mem, info.inst_vcpu, info.inst_disk = mem, vcpu, disk
        self._s.add(info)
        loc = self._s.get(InstLoc, uuid) or InstLoc(uuid=uuid)
        loc.core = core_idx
        self._s.add(loc)

    def remove(self, uuid: str) -> None:
        for model in (InstInfo, InstLoc):
            row = self._s.get(model, uuid)
            if row is not None:
                self._s.delete(row)


class SubnetRepository(Repository):
    ROW_ID = 1

    def last(self) -> str:
        row = self._s.scalar(select(SubnetRow).where(SubnetRow.id == self.ROW_ID).with_for_update())
        return row.last_subnet if row else "10.0.0.1"

    def set_last(self, value: str) -> None:
        row = self._s.get(SubnetRow, self.ROW_ID)
        if row is None:
            self._s.add(SubnetRow(id=self.ROW_ID, last_subnet=value))
        else:
            row.last_subnet = value
