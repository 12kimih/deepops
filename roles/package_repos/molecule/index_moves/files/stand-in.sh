#!/bin/sh
# In the place of dnf and apt-get: at a download it publishes what the next line of
# /srv/moves/next says ("before" or "after" it, and publish.sh's arguments), and does the download.
when='' what=''
case " $* " in
*" --downloadonly "* | *" --download-only "*)
    read -r when what </srv/moves/next || true
    sed -i 1d /srv/moves/next
    echo x >>/srv/moves/downloads
    ;;
esac
# shellcheck disable=SC2086 # its arguments
[ "$when" != before ] || /srv/moves/publish.sh $what >/dev/null 2>&1
"/usr/bin/${0##*/}" "$@"
rc=$?
# shellcheck disable=SC2086
[ "$when" != after ] || /srv/moves/publish.sh $what >/dev/null 2>&1
exit "$rc"
