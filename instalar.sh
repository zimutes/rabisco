#!/usr/bin/env bash
# Instala o Rabisco para o utilizador atual (GNOME em Wayland):
#   comando ~/.local/bin/rabisco, entrada no menu, arranque residente com a sessão e atalho de teclado.
# Pode correr-se de novo depois de atualizar o código: reinicia a instância residente.
# Outro atalho:  RABISCO_ATALHO='<Super><Shift>s' ./instalar.sh
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="$HOME/.local/bin/rabisco"
ATALHO="${RABISCO_ATALHO:-<Super>s}"
APP_ID=pt.zimutes.Rabisco
MK=org.gnome.settings-daemon.plugins.media-keys
KB=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/rabisco/

python3 -c "import cairo, gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); gi.require_version('Xdp','1.0')" 2>/dev/null || {
  echo "Faltam dependências. Fedora: sudo dnf install python3-gobject python3-cairo gtk4 libadwaita libportal"
  echo "                     Debian: sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-xdp-1.0"
  exit 1
}

mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.config/autostart"

# Lançador: se a app já está a correr pede a captura por D-Bus (instantâneo); senão arranca-a.
cat > "$BIN" <<EOF
#!/usr/bin/env bash
if [ \$# -eq 0 ] && gdbus call --session --dest $APP_ID --object-path /${APP_ID//.//} --method org.freedesktop.Application.Activate '{}' >/dev/null 2>&1; then
  exit 0
fi
exec python3 "$DIR/rabisco.py" "\$@"
EOF
chmod +x "$BIN"

cat > "$HOME/.local/share/applications/$APP_ID.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Rabisco
Comment=Captura parte do ecrã e deixa riscar ou escrever por cima · by zimutek
Exec=$BIN
Icon=applets-screenshooter
Terminal=false
Categories=Utility;Graphics;
Keywords=captura;screenshot;snip;recorte;anotar;
StartupNotify=false
EOF

cat > "$HOME/.config/autostart/$APP_ID.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Rabisco (residente)
Exec=$BIN --background
NoDisplay=true
X-GNOME-Autostart-enabled=true
EOF

# Atalho de teclado
atuais="$(gsettings get $MK custom-keybindings)"
novos="$(python3 -c '
import ast, sys
cur, path = sys.argv[1], sys.argv[2]
lst = [] if cur.startswith("@as") else ast.literal_eval(cur)
print(lst if path in lst else lst + [path])' "$atuais" "$KB")"
gsettings set $MK custom-keybindings "$novos"
gsettings set $MK.custom-keybinding:$KB name 'Rabisco'
gsettings set $MK.custom-keybinding:$KB command "$BIN"
gsettings set $MK.custom-keybinding:$KB binding "$ATALHO"

# Super+S é, por omissão, o atalho das Definições rápidas do GNOME: liberta-o.
if [ "$(gsettings get org.gnome.shell.keybindings toggle-quick-settings)" = "['$ATALHO']" ]; then
  gsettings set org.gnome.shell.keybindings toggle-quick-settings "[]"
  echo "Nota: $ATALHO deixou de abrir as Definições rápidas (repor: gsettings reset org.gnome.shell.keybindings toggle-quick-settings)"
fi

# (Re)arranca a instância residente com o código atual.
if gdbus introspect --session --dest $APP_ID --object-path /${APP_ID//.//} >/dev/null 2>&1; then
  "$BIN" --sair || true
  sleep 1
fi
setsid -f "$BIN" --background >/dev/null 2>&1 < /dev/null

echo "Rabisco instalado. Atalho: $ATALHO"
echo "Na primeira captura o GNOME pede autorização para capturar o ecrã: escolhe Permitir."
