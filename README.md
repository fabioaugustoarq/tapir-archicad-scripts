# Tapir Archicad — Instalador Automático & Scripts Customizados

Repositório com todos os scripts de automação para **Archicad** (via **Tapir Add-On** e **Tapir MCP**) e um instalador completo de **1 comando**.

## Instalação com 1 Comando (Windows)

Abra o **PowerShell** (ou **CMD**) e execute:

**No PowerShell:**
```powershell
irm https://raw.githubusercontent.com/fabioaugustoarq/tapir-archicad-scripts/main/install.ps1 | iex
```

**No CMD (Prompt de Comando):**
```cmd
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/fabioaugustoarq/tapir-archicad-scripts/main/install.ps1 | iex"
```

### O que o instalador faz automaticamente:
1. Verifica e instala **Git**, **uv** e **Python 3.12** (se não estiverem instalados).
2. Clona este repositório e configura o ambiente virtual (`.venv`) com todas as dependências (`ezdxf`, `requests`, `beautifulsoup4`, `truststore`, `numpy`).
3. Baixa e executa a última versão do **Tapir Add-On** para Archicad (`ENZYME-APD/tapir-archicad-automation`).
4. Vincula `Documentos\Tapir\custom-scripts` diretamente à pasta `custom-scripts\` deste repositório (via Junction), para que qualquer script novo ou editado já fique pronto para enviar ao GitHub.
5. Baixa opcionalmente o **LibreDWG** (`dwg2dxf.exe`) para conversão de arquivos DWG da Santa Luzia.
6. Pergunta se você deseja configurar o servidor **MCP (`tapir-archicad-mcp`)** em um Agente de IA (**Antigravity**, **Claude Desktop**, **Cursor** ou outro) e configura tudo automaticamente.

## Como atualizar o GitHub quando criar ou editar scripts

Como `Documentos\Tapir\custom-scripts` fica conectado diretamente ao repositório, basta rodar na pasta do repositório:

```powershell
.\sync-and-push.ps1
```

Ou manualmente:
```bash
git add .
git commit -m "Adiciona novo script"
git push
```

## Scripts incluídos

### Scripts na raiz (Rodapés & Perfis DXF)
- `automacao_rodapes.py` — Cria Perfis Complexos e Favoritos de rodapés no Archicad a partir de DXFs via Tapir MCP.
- `baixar_dwgs.py` — Baixa DWGs do catálogo Santa Luzia e converte para DXF via LibreDWG.
- `dxf_profile_extractor.py` — Extrai contornos e arcos de arquivos DXF.

### Scripts Customizados (`custom-scripts/`)
- `criar_laje_base_por_zonas.py` — Cria Laje de Base contínua em todos os pavimentos a partir das Zonas.
- `criar_zonas_por_paredes.py` — Cria Zonas automaticamente a partir de ambientes fechados por paredes.
- `rea/rodapes.py` — Gera rodapés ao longo de paredes selecionadas com desconto de portas.
- `rea/soleiras_peitoris.py` — Automação de soleiras e peitoris.
- `rea/fita_led.py` — Automação de fitas de LED.
- `rea/revestimentos.py` — Automação de revestimentos.
- `rea/numerador.py` — Numerador automático.
- `rea/espacador_cotas.py` — Espaçador de cotas.
- `rea/verificar_angulo_paredes.py` — Verificação de ângulos de paredes.
- `rea/analisar_iluminacao_ventilacao_barbacena.py` — Análise de iluminação e ventilação.
- `Terreno/modelar_terreno_dwg.py` — Modelagem de terreno a partir de DWG.
- `Terreno/simplificar_malha.py` — Simplificação de malha de terreno.
- `Terreno/terraplenagem_talude.py` — Terraplenagem e taludes.
