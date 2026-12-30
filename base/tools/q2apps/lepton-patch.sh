#!/bin/bash
# Made by tools/make_lepton_patch.py from image/src/init/init: edit it there.
NR=""; log() { echo "$*"; }
LL="$NR/home/steamos/.local/share/Steam/steamapps/common/Lepton/liblepton"
if [ -f "$LL/mounting.sh" ]; then
  for f in mounting.sh properties.sh; do
    if [ -f "$LL/$f.q2orig" ]; then
      # Lepton updated by Steam since the last boot -> new original; otherwise start from the saved original
      grep -q 'q2:' "$LL/$f" || cp -a "$LL/$f" "$LL/$f.q2orig"
      cp -a "$LL/$f.q2orig" "$LL/$f"
    else cp -a "$LL/$f" "$LL/$f.q2orig"; fi
  done
  if [ ! -e "$NR/var/lib/q2/lepton_nopatch" ]; then
    LP=""
    if grep -q 'podman_mount_entry "/dev/dri/renderD128" "/dev/kgsl-3d0" rw' "$LL/mounting.sh"; then
      sed -i 's|^\( *\)podman_mount_entry "/dev/dri/renderD128" "/dev/kgsl-3d0" rw|\1if [[ -e /dev/kgsl-3d0 ]]; then podman_mount_entry "/dev/kgsl-3d0" "/dev/kgsl-3d0" rw; else podman_mount_entry "/dev/dri/renderD128" "/dev/kgsl-3d0" rw; fi  # q2: real KGSL on the Quest|' "$LL/mounting.sh" && LP="$LP real-kgsl"
    fi
    # desk-278 TEST: the Android container shares SteamOS's network namespace, so Android's SteamVR client can reach the
    # SteamVR server's abstract socket (/steamvr/SteamVR_Namespace; desk-277: "Unable to connect to pipe errno=111").
    # Off: sudo touch /var/lib/q2/lepton_pasta
    for f in networking.sh; do [ -f "$LL/$f.q2orig" ] || cp -a "$LL/$f" "$LL/$f.q2orig"; grep -q 'q2:' "$LL/$f" && cp -a "$LL/$f.q2orig" "$LL/$f"; done
    # desk-281: decided at each launch - separate network (pasta) until the app has started once (Lepton installs over adb
    # through pasta's port forward; on the shared network the install hung, desk-279), shared network after that.
    # desk-411: Lepton's own setup again, as on the Steam Frame: every container on its own network (pasta, a real eth0
    # with Lepton's static config, DNS forwarded).  On the shared network Android found no eth0, brought no network up and
    # resolved no names (VRChat could not log in).  SteamVR's abstract sockets are reached through q2vrrelay, which
    # q2leptonlog attaches to each container.  The old shared network: /var/lib/q2/lepton_hostnet
    if grep -q 'print "--network=pasta:' "$LL/networking.sh"; then
      sed -i 's|^\( *\)print "--network=pasta:\(.*\)"$|\1if [[ -e /var/lib/q2/lepton_hostnet ]]; then print "--network=host"; else print "--network=pasta:\2"; fi  # q2: own network + q2vrrelay|' "$LL/networking.sh" && LP="$LP net-pasta"
    fi
    # desk-280: keep VRChat's prepared install when a run ends early (Lepton deletes it after every early exit -> each test
    # reinstalled the 327 MB app).  Lepton's own LEPTON_NO_CLEANUP switch, on by default here; off: /var/lib/q2/lepton_cleanup
    for f in liblepton.sh; do [ -f "$LL/$f.q2orig" ] || cp -a "$LL/$f" "$LL/$f.q2orig"; grep -q 'q2:' "$LL/$f" && cp -a "$LL/$f.q2orig" "$LL/$f"; done
    if [ ! -e "$NR/var/lib/q2/lepton_cleanup" ] && grep -q 'LEPTON_NO_CLEANUP:-false}' "$LL/liblepton.sh"; then
      sed -i 's/LEPTON_NO_CLEANUP:-false}/LEPTON_NO_CLEANUP:-true}/' "$LL/liblepton.sh" && echo "# q2: LEPTON_NO_CLEANUP default true (desk-280)" >> "$LL/liblepton.sh" && LP="$LP keep-install"
      # desk-400: ...but not when the app itself changed or its install failed.  After VRChat's Steam update (Oct 29) Lepton
      # said "The app has changed, baked app data will be cleared" and then skipped it, so Android kept the old install
      # record, found no base.apk under /data/app and dropped VRChat ("Skipping PackageSetting ... missing metadata").
      sed -i 's/^    if \[\[ "\${LEPTON_NO_CLEANUP:-true}" != "false" \]\]; then$/    if [[ "${LEPTON_NO_CLEANUP:-true}" != "false" \&\& "$REASON" != "app or depot changed" \&\& "$REASON" != "app installation failure" ]]; then  # q2: early-exit cleanups only (desk-400)/' "$LL/liblepton.sh" && LP="$LP rebake-on-update"
      # desk-401: install Steam-launched apps WITHOUT adb.  Lepton installs with "adb install" over the container's adbd;
      # on the shared network (needed: SteamVR's IPC sockets are abstract, per network namespace) that adbd resets every
      # host connection ("offline"), so the install hung forever (desk-279: why the first run used to need pasta).  The APK
      # is copied into the container and installed by Android's own package manager instead - works on any network.
      # Non-Steam launches keep Lepton's adb path.  Off: LEPTON_Q2_ADB_INSTALL=1.
      # Lepton 3.3.11 installs with "pm" itself and links the APK instead of copying it: leave that one alone.
      if grep -q 'adb.* install' "$LL/liblepton.sh" && grep -q '^function install_app()$' "$LL/liblepton.sh" && ! grep -q 'q2_install_apk' "$LL/liblepton.sh"; then
        awk '
          /^function install_app\(\)$/ && !d {
            print "function q2_install_apk()   # q2: desk-401 - pm install inside the container instead of adb"
            print "{"
            print "    podman cp \"$1\" \"lepton-${LEPTON_CONTEXT}:/data/local/tmp/q2install.apk\" || return 1"
            print "    podman_attach --no-term sh -c \"pm install -r -g /data/local/tmp/q2install.apk; r=\\$?; rm -f /data/local/tmp/q2install.apk; exit \\$r\" </dev/null"
            print "}"
            print ""
            d = 1
          }
          { print }
          /^function install_app\(\)$/ { inf = 1 }
          inf && /^        ret=0$/ && !r {
            print "        if is_steamlaunch && [[ \"${LEPTON_Q2_ADB_INSTALL:-}\" != 1 ]]; then   # q2: desk-401"
            print "            q2_install_apk \"${APK_PATH}\" && return 0"
            print "            println \"App installation failed!\""
            print "            export LEPTON_DUMP_LOGCAT=1"
            print "            kill_container \"${LEPTON_CONTEXT}\""
            print "            clear_baked_app_data \"app installation failure\""
            print "            return 1"
            print "        fi"
            r = 1
          }
        ' "$LL/liblepton.sh" > "$LL/liblepton.sh.q2new" && grep -q 'q2_install_apk' "$LL/liblepton.sh.q2new" \
          && cat "$LL/liblepton.sh.q2new" > "$LL/liblepton.sh" && LP="$LP install-without-adb"
        rm -f "$LL/liblepton.sh.q2new"
      fi
    fi
    # desk-276: Android's first boot on the Quest takes ~3 min (it also prepares the 327 MB VRChat app); Lepton gave the
    # app 60 s to appear, so VRChat never showed.  5 min instead (LEPTON_APP_LAUNCH_TIMEOUT still overrides).
    if grep -q 'LEPTON_APP_LAUNCH_TIMEOUT:-60}' "$LL/properties.sh"; then
      sed -i 's/LEPTON_APP_LAUNCH_TIMEOUT:-60}/LEPTON_APP_LAUNCH_TIMEOUT:-300}/' "$LL/properties.sh" && LP="$LP launch-300s"
    fi
    # Local Quest APKs (q2apps/apk.py): report the real headset to them (Unity's Oculus plug-in quits on "Valve Lepton") and
    # give them SteamVR's OpenXR loader in place of the APK's Oculus one, by build ID as Lepton's soreplacements.txt does.
    # Both only when the launcher asks through its environment; Steam's own Android games keep Lepton's values.
    if grep -q 'props_echo "ro.product.model=Lepton"$' "$LL/properties.sh" && grep -q 'props_echo "ro.product.manufacturer=Valve"$' "$LL/properties.sh"; then
      sed -i -e 's|props_echo "ro.product.model=Lepton"$|props_echo "ro.product.model=${LEPTON_Q2_MODEL:-Lepton}"  # q2: local Quest APKs|' \
        -e 's|^\( *\)props_echo "ro.product.manufacturer=Valve"$|\1props_echo "ro.product.manufacturer=${LEPTON_Q2_MANUFACTURER:-Valve}"  # q2: local Quest APKs\n\1if [[ -n "${LEPTON_Q2_XRLOADER:-}" ]]; then props_echo "ro.lepton.soreplace.${LEPTON_Q2_XRLOADER}=/data/steamvr/runtime/bin/androidarm64/libopenxr_loader.so"; fi  # q2: local Quest APKs|' "$LL/properties.sh" && LP="$LP quest-apk"
    fi
    # desk-274: ION + ashmem (also as /dev/ashmem<boot id>, the name Android 11 opens) right after the KGSL mount, whatever
    # form that line has (a hand-edited mounting.sh broke desk-273's anchor)
    if ! grep -q 'q2: ashmem' "$LL/mounting.sh" && grep -q 'podman_mount_entry "/dev/kgsl-3d0" "/dev/kgsl-3d0" rw' "$LL/mounting.sh"; then
      awk '{print} /podman_mount_entry "\/dev\/kgsl-3d0" "\/dev\/kgsl-3d0" rw/ && !d {d=1
        print "        [[ -e /dev/ion ]] && podman_mount_entry \"/dev/ion\" \"/dev/ion\" rw  # q2: ion"
        print "        podman_cmdline --security-opt unmask=/proc/sys  # q2: Android sets its own network sysctls (desk-277: read-only /proc/sys -> Ethernet setup restarted ~1500x/min, load 19, headset froze)"
        print "        if [[ -e /dev/ashmem ]]; then podman_mount_entry \"/dev/ashmem\" \"/dev/ashmem\" rw; podman_mount_entry \"/dev/ashmem\" \"/dev/ashmem$(cat /proc/sys/kernel/random/boot_id)\" rw; fi  # q2: ashmem"}' \
        "$LL/mounting.sh" > "$LL/mounting.sh.q2tmp" && mv "$LL/mounting.sh.q2tmp" "$LL/mounting.sh" && chmod 755 "$LL/mounting.sh" && LP="$LP ion+ashmem"
    fi
    # the OpenXR layer Quest APKs need (image/src/questapk), only in containers of such a launch
    if ! grep -q 'q2: quest layer' "$LL/mounting.sh" && grep -q 'podman_mount_entry "/dev/kgsl-3d0" "/dev/kgsl-3d0" rw' "$LL/mounting.sh"; then
      awk '{print} /podman_mount_entry "\/dev\/kgsl-3d0" "\/dev\/kgsl-3d0" rw/ && !d {d=1
        print "        if [[ -n \"${LEPTON_Q2_XRLOADER:-}\" && -e /usr/share/q2quest/XrApiLayer_Q2_quest.json ]]; then podman_mount_entry /usr/share/q2quest/XrApiLayer_Q2_quest.json /vendor/etc/openxr/1/api_layers/implicit.d/XrApiLayer_Q2_quest.json ro; podman_mount_entry /usr/share/q2quest/libXrApiLayer_Q2_quest.so /data/q2quest/libXrApiLayer_Q2_quest.so ro; fi  # q2: quest layer"}' \
        "$LL/mounting.sh" > "$LL/mounting.sh.q2tmp" && mv "$LL/mounting.sh.q2tmp" "$LL/mounting.sh" && chmod 755 "$LL/mounting.sh" && LP="$LP quest-layer"
    fi
    if [ -f "$NR/usr/share/guestos/android/vendor/.q2gpu" ] && grep -q 'props_echo "ro.hardware.gralloc=minigbm_msm"' "$LL/properties.sh"; then
      sed -i 's|props_echo "ro.hardware.gralloc=minigbm_msm"|props_echo "ro.hardware.gralloc=minigbm_gbm_mesa"  # q2: GBM (zink/Turnip-KGSL) graphics memory|' "$LL/properties.sh" && LP="$LP gralloc-gbm_mesa"
    fi
    # desk-268: with gbm_mesa, the Frame's allocator@4.0 (minigbm_msm) stays listed but never starts -> surfaceflinger waited
    # for it forever and Android stopped after ~80 s.  Lepton's own functions take it out (clients fall back to 2.0).
    if [ -f "$NR/usr/share/guestos/android/vendor/.q2gpu" ] && grep -q '^            disable_qti_display$' "$LL/mounting.sh"; then
      sed -i 's|^            disable_qti_display$|            disable_qti_display; disable_default_allocator  # q2: allocator 2.0 (gbm_mesa) only|' "$LL/mounting.sh" && LP="$LP no-allocator4"
    fi
    chown 1000:1000 "$LL"/*.sh 2>/dev/null
    log "desk-264: Lepton script edits:${LP:- none (lines not found - Lepton changed?)}"
  else log "desk-264: Lepton script edits off (/var/lib/q2/lepton_nopatch)"; fi
fi
