from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


@deconstructible
class DatabaseStorage(Storage):
    """Keeps uploads in the database: the server disk is erased on every restart."""

    def _files(self):
        from .models import StoredFile
        return StoredFile.objects

    def _save(self, name, content):
        content.seek(0)
        self._files().create(name=name, content=content.read())
        content.seek(0)
        return name

    def _open(self, name, mode='rb'):
        row = self._files().filter(name=name).first()
        if row is None:
            raise FileNotFoundError(name)
        return ContentFile(bytes(row.content), name=name)

    def exists(self, name):
        return self._files().filter(name=name).exists()

    def delete(self, name):
        self._files().filter(name=name).delete()

    def size(self, name):
        with self._open(name) as f:
            return f.size

    def url(self, name):
        return '#'
