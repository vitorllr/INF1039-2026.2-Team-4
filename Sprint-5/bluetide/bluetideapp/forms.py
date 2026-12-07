from django import forms

from .models import Usuario


class PerfilForm(forms.ModelForm):
    class Meta:
        model = Usuario
        fields = [
            "nome",
            "cidade",
            "estado",
            "perfil_praia",
            "meio_transporte_preferido",
            "regiao_padrao",
            "usar_localizacao_celular",
            "economia_dados",
            "alertas_mudanca",
        ]
        widgets = {
            "perfil_praia": forms.RadioSelect,
            "meio_transporte_preferido": forms.RadioSelect,
            "regiao_padrao": forms.RadioSelect,
        }
        error_messages = {
            "nome": {"required": "Escreva seu nome."},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        transporte = self.fields["meio_transporte_preferido"]
        transporte.choices = Usuario.TRANSPORTE_CHOICES
        transporte.required = False

    def clean_nome(self):
        nome = " ".join(self.cleaned_data["nome"].split())
        if not nome:
            raise forms.ValidationError("Escreva seu nome.")
        return nome

    def clean_cidade(self):
        return " ".join(self.cleaned_data["cidade"].split())

    def clean_estado(self):
        estado = self.cleaned_data["estado"].strip().upper()
        if estado and (len(estado) != 2 or not estado.isalpha()):
            raise forms.ValidationError("Use a sigla do estado com 2 letras, como RJ.")
        return estado