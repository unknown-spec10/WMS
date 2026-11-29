from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Application user with a role used by the API's RBAC checks."""

    class Role(models.TextChoices):
        ADMIN = "ADMIN", "Admin"
        AUDITOR = "AUDITOR", "Auditor"
        TECHNICIAN = "TECHNICIAN", "Technician"

    role = models.CharField(
        max_length=16,
        choices=Role.choices,
        default=Role.TECHNICIAN,
    )
    token_version = models.PositiveIntegerField(default=1)

    def __str__(self):
        return self.username
