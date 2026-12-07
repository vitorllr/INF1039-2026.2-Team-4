from django.db import migrations, models


def preencher_demo(apps, schema_editor):
    Usuario = apps.get_model("bluetideapp", "Usuario")
    Usuario.objects.filter(username="demo", cidade="").update(
        cidade="Rio de Janeiro",
        estado="RJ",
        meio_transporte_preferido="bicicleta",
        usar_localizacao_celular=True,
        economia_dados=True,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("bluetideapp", "0003_favorito_por_ponto"),
    ]

    operations = [
        migrations.AddField(
            model_name="usuario",
            name="alertas_mudanca",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="usuario",
            name="economia_dados",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="usuario",
            name="perfil_praia",
            field=models.CharField(
                choices=[
                    ("tranquilo", "Banho tranquilo"),
                    ("surf", "Surf iniciante"),
                    ("neutro", "Sem preferência"),
                ],
                default="tranquilo",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="usuario",
            name="regiao_padrao",
            field=models.CharField(
                choices=[
                    ("ipanema", "Ipanema"),
                    ("zona-sul", "Zona Sul"),
                    ("baia", "Urca a Glória"),
                    ("oeste", "Barra e Zona Oeste"),
                    ("ilha", "Ilha do Governador e Ramos"),
                    ("paqueta", "Paquetá"),
                    ("todos", "Todos"),
                ],
                default="ipanema",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="usuario",
            name="meio_transporte_preferido",
            field=models.CharField(
                blank=True,
                choices=[
                    ("a_pe", "A pé"),
                    ("bicicleta", "Bicicleta"),
                    ("transporte_publico", "Metrô ou ônibus"),
                    ("carro", "Carro"),
                ],
                max_length=50,
            ),
        ),
        migrations.RunPython(preencher_demo, migrations.RunPython.noop),
    ]