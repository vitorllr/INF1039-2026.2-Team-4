"""Favorito passa a apontar para o slug do ponto no catálogo, não para a tabela Praia.

Nada no app gravava nesta tabela antes, então não há linhas para converter.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("bluetideapp", "0002_demo_user")]

    operations = [
        migrations.RemoveConstraint(model_name="favorito", name="favorito_unico"),
        migrations.RemoveField(model_name="favorito", name="praia"),
        migrations.AddField(
            model_name="favorito",
            name="ponto",
            field=models.SlugField(default="", max_length=120),
            preserve_default=False,
        ),
        migrations.AddConstraint(
            model_name="favorito",
            constraint=models.UniqueConstraint(fields=("usuario", "ponto"), name="favorito_unico"),
        ),
    ]
