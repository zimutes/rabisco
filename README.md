# Rabisco

Captura de parte do ecrã com anotação por cima, ao estilo do Snipping Tool do Windows,
para GNOME em Wayland e pensado para o touchpad do portátil.

**Super+S** → escolhe a área (a seleção é a do próprio GNOME) → risca, sublinha ou escreve →
**Ctrl+C** copia a imagem já anotada.

## Instalar

```bash
./instalar.sh                                   # atalho Super+S
RABISCO_ATALHO='<Super><Shift>s' ./instalar.sh  # outro atalho
```

Precisa de Python 3 com PyGObject, GTK 4, libadwaita e libportal
(no Fedora já vêm com o GNOME; no Debian: `python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-xdp-1.0`).

O script instala o comando `~/.local/bin/rabisco`, a entrada no menu e o arranque residente
com a sessão, e liga o atalho. Como Super+S é por omissão o atalho das Definições rápidas
do GNOME, esse atalho fica livre (o menu continua a abrir com o rato).
Depois de mudar o código, corre `./instalar.sh` de novo para reiniciar a instância residente.
Para desinstalar: `./desinstalar.sh`.

## Teclas

| Tecla | Ação |
|---|---|
| **Ctrl premido** | caneta em baixo: desenha só de mexer o dedo, sem segurar o clique |
| clique · clique | setas e formas: clique no início e clique no fim, sem arrastar |
| Shift | a direito (ângulos de 15°), quadrado ou círculo |
| P M A R E T B | caneta, marcador, seta, retângulo, elipse, texto, censurar |
| 1 – 6 | vermelho, amarelo, verde, azul, preto, branco |
| + / − | espessura (ou tamanho do texto) |
| Ctrl+C | copiar a imagem anotada |
| Ctrl+S / Ctrl+Shift+S | guardar em `Imagens/Capturas de ecrã` / guardar como… |
| Ctrl+Z / Ctrl+Shift+Z | desfazer / refazer |
| pinça · Ctrl+scroll · 0 | zoom · zoom · ajustar à janela |
| scroll com dois dedos | deslocar quando há zoom |
| N | nova captura |
| Esc | cancelar o que está a meio, ou fechar |

Texto: clica onde queres escrever; Enter termina, Shift+Enter muda de linha.

## Como funciona

- **Captura** pelo portal `org.freedesktop.portal.Screenshot` em modo interativo: o GNOME mostra
  a sua própria seleção de área ou janela, por isso não há pedidos de permissão. O portal
  grava um `~/Imagens/Screenshot*.png` a cada pedido; o Rabisco apaga esse ficheiro depois de o abrir.
- **Residente**: a app arranca com a sessão sem janela. O atalho só envia um `Activate` por
  D-Bus, por isso a seleção abre logo. Também mantém a imagem copiada na área de transferência
  depois de fechares a janela (em Wayland, a cópia desaparece quando a app que a fez sai).
- **Ao abrir**, a captura vai logo para a área de transferência, como no Snipping Tool.
  Ctrl+C substitui-a pela versão anotada.
- **Touchpad**: traço estabilizado (média exponencial), traços quase retos endireitados
  (e alinhados na horizontal ou vertical se estiverem perto disso), marcador em modo
  *multiply* para o texto por baixo continuar legível.
- **Censurar** não é pixelização a sério: são blocos da cor média da zona com ruído aleatório.
  Parecem pixelizados mas não guardam nada do original (a pixelização normal de texto pode ser revertida).

## Opções da linha de comandos

```
rabisco               captura (ou pede-a à instância residente)
rabisco --background  arranca residente sem capturar
rabisco --abrir F...  abre imagens existentes para anotar
rabisco --sair        termina a instância residente
```
