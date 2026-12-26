#!/bin/sh
# publish.sh VERSION [only]: the repository of http://127.0.0.1:8000 holds the package `moves`
# up to VERSION (or it alone, as an archive that drops what it replaces), built here, and its
# index says so. Version 5 brings moves-extra too.
set -e
mkdir -p /srv/moves/repo /srv/moves/built
cd /srv/moves
rm -rf repo/*
if [ -x /usr/bin/dnf ]; then # not the stand-in, first on the PATH here
    build() { # build NAME VERSION [REQUIRES]
        [ -e "built/$1-$2-1.noarch.rpm" ] && return
        printf 'Name: %s\nVersion: %s\nRelease: 1\nSummary: x\nLicense: x\nBuildArch: noarch\n%s\n%%description\nx\n%%files\n' \
            "$1" "$2" "${3:+Requires: $3}" >"$1.spec"
        rpmbuild --quiet -bb --define '_rpmdir /srv/moves/rpms' "$1.spec"
        mv "rpms/noarch/$1-$2-1.noarch.rpm" built/
    }
else
    build() {
        [ -e "built/$1-$2-1.all.deb" ] && return
        mkdir -p "tree/$1-$2/DEBIAN"
        printf 'Package: %s\nVersion: %s-1\nArchitecture: all\nMaintainer: x <x@example.com>\nDescription: x\n%s' \
            "$1" "$2" "${3:+Depends: $3
}" >"tree/$1-$2/DEBIAN/control"
        dpkg-deb --build --root-owner-group "tree/$1-$2" "built/$1-$2-1.all.deb" >/dev/null
    }
fi
build moves-extra 1
cp built/moves-extra-1-* repo/
for v in $([ -n "${2:-}" ] && echo "$1" || seq "$1"); do
    if [ "$v" = 5 ]; then build moves 5 moves-extra; else build moves "$v"; fi
    cp "built/moves-$v"-* repo/
done
if [ -x /usr/bin/dnf ]; then # not the stand-in, first on the PATH here
    createrepo_c -q repo
    sleep 2 # past the repository's metadata_expire
else
    for deb in repo/*.deb; do
        dpkg-deb --field "$deb"
        printf 'Filename: ./%s\nSize: %s\nSHA256: %s\n\n' "${deb#repo/}" "$(stat -c %s "$deb")" \
            "$(sha256sum "$deb" | cut -d' ' -f1)"
    done >repo/Packages
    /usr/bin/apt-get -q update -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/moves.list \
        -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0
fi
