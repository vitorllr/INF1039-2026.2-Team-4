from django.contrib.auth.hashers import make_password
from django.db import migrations

# Usuário público de demonstração. Não é segredo: está documentado no README.
DEMO_USERNAME = "demo"
DEMO_PASSWORD = "bluetide-demo"


def create_demo_user(apps, schema_editor):
    Usuario = apps.get_model("bluetideapp", "Usuario")
    Usuario.objects.update_or_create(
        username=DEMO_USERNAME,
        defaults={
            "nome": "Pedro Santos",
            "email": "demo@bluetide.example",
            "password": make_password(DEMO_PASSWORD),
        },
    )


def delete_demo_user(apps, schema_editor):
    apps.get_model("bluetideapp", "Usuario").objects.filter(username=DEMO_USERNAME).delete()


class Migration(migrations.Migration):
    dependencies = [("bluetideapp", "0001_initial")]
    operations = [migrations.RunPython(create_demo_user, delete_demo_user)]
