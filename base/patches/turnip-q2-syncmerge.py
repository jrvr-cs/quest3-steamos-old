#!/usr/bin/env python3
# turnip-q2-syncmerge.py - games no longer crash in vkQueueSubmit2 when one submit waits on several things (desk-439).
#
# Beat Saber (Proton, D3D11 -> DXVK) died a few seconds after its start: "vkQueueSubmit2 Exception 0xc0000005", a NULL
# read in Turnip's kgsl_syncobj_merge(), which folds all waits of a submit into the one sync point KGSL takes:
#   - a wait on a GPU timestamp followed by one on a fence fd: it converted the wrong one of the two (the fd, whose
#     queue is NULL) -> crash;
#   - timestamps of two different queues: it merged with fd -1, so the merge failed and both waits were lost;
#   - any failed merge (e.g. no file descriptors left) also lost the waits without a word.
# Now both sides become fence fds and are merged; if that fails, the wait happens on the CPU instead of being dropped.
#
# Also in the window-system code: vkGetSemaphoreFdKHR(SYNC_FD) answers -1 for "already signalled" (KGSL does that for
# submits without commands).  wsi_signal_dma_buf_from_semaphore() handed that -1 to the kernel -> "failed to import sync
# file 'Invalid argument'" -> VK_ERROR_OUT_OF_HOST_MEMORY -> the game rebuilt its window's swapchain again and again.
#
# Usage: python3 turnip-q2-syncmerge.py <mesa source dir>     (fails loudly if an anchor is not found)
import os, sys

root = sys.argv[1] if len(sys.argv) > 1 else "."

def cut(s, start, end, new, what):
    a = s.find(start)
    b = s.find(end, a + 1)
    if a < 0 or b < 0 or s.count(start) != 1:
        sys.exit(f"turnip-q2-syncmerge: anchor not found: {what}")
    return s[:a] + new + s[b:]

p = os.path.join(root, "src/freedreno/vulkan/tu_knl_kgsl.cc")
s = open(p, encoding="utf-8").read()
MERGE = """/* q2 (turnip-q2-syncmerge.py): make ret wait for sync as well.  Neither of them is signalled or unsignalled. */
static void
q2_syncobj_add(struct kgsl_syncobj *ret, const struct kgsl_syncobj *sync)
{
   const bool ret_ts = ret->state == KGSL_SYNCOBJ_STATE_TS;
   const bool sync_ts = sync->state == KGSL_SYNCOBJ_STATE_TS;
   int a = ret_ts ? kgsl_syncobj_ts_to_fd(ret) : ret->fd;
   int b = sync_ts ? kgsl_syncobj_ts_to_fd(sync) : sync->fd;
   int merged = (a >= 0 && b >= 0) ? sync_merge("tu_sync", a, b) : -1;

   if (merged < 0) {
      /* never lose a wait: do this one on the CPU, ret stays as it was */
      mesa_loge("q2-turnip: merging two fences failed (%s), waiting on the CPU",
                strerror(errno));
      if (sync_ts)
         kgsl_queue_wait_fence(sync->queue, sync->timestamp, 10000000000ull);
      else if (sync->fd >= 0)
         sync_wait(sync->fd, 10000);
      if (ret_ts && a >= 0)
         close(a);
   } else {
      if (a >= 0)
         close(a);
      ret->state = KGSL_SYNCOBJ_STATE_FD;
      ret->fd = merged;
   }
   if (sync_ts && b >= 0)
      close(b);
}

/* Merges multiple kgsl_syncobjs into a single one which is only signalled
 * after all submitted syncobjs are signalled.  The caller owns the result.
 */
static struct kgsl_syncobj
kgsl_syncobj_merge(const struct kgsl_syncobj **syncobjs, uint32_t count)
{
   struct kgsl_syncobj ret = {};
   kgsl_syncobj_init(&ret, true);

   for (uint32_t i = 0; i < count; ++i) {
      const struct kgsl_syncobj *sync = syncobjs[i];

      if (sync->state == KGSL_SYNCOBJ_STATE_SIGNALED)
         continue;

      if (sync->state == KGSL_SYNCOBJ_STATE_UNSIGNALED) {
         kgsl_syncobj_reset(&ret);
         return ret;
      }

      if (ret.state == KGSL_SYNCOBJ_STATE_SIGNALED) {
         int fd = -1;
         if (sync->state == KGSL_SYNCOBJ_STATE_FD) {
            fd = os_dupfd_cloexec(sync->fd);
            if (fd < 0) {
               if (sync->fd >= 0)
                  sync_wait(sync->fd, 10000);
               continue;
            }
         }
         ret.state = sync->state;
         ret.queue = sync->queue;
         ret.timestamp = sync->timestamp;
         ret.fd = fd;
      } else if (ret.state == KGSL_SYNCOBJ_STATE_TS &&
                 sync->state == KGSL_SYNCOBJ_STATE_TS &&
                 ret.queue == sync->queue) {
         ret.timestamp = max_ts(ret.timestamp, sync->timestamp);
      } else {
         q2_syncobj_add(&ret, sync);
      }
   }

   return ret;
}

"""
s = cut(s, "static int\nsync_merge_close(", "struct vk_kgsl_syncobj\n{", MERGE, "kgsl_syncobj_merge")
if "sync_merge_close" in s:
    sys.exit("turnip-q2-syncmerge: sync_merge_close is used elsewhere")
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("turnip-q2-syncmerge: patched tu_knl_kgsl.cc")

p = os.path.join(root, "src/vulkan/wsi/wsi_common_drm.c")
s = open(p, encoding="utf-8").read()
old = "   result = wsi_dma_buf_import_sync_file(image->dma_buf_fd, sync_file_fd);\n   close(sync_file_fd);\n"
new = ("   /* q2: -1 = already signalled, nothing to wait for (turnip-q2-syncmerge.py) */\n"
       "   if (sync_file_fd < 0)\n"
       "      return VK_SUCCESS;\n\n") + old
if s.count(old) != 1:
    sys.exit(f"turnip-q2-syncmerge: wsi_common_drm.c: anchor found {s.count(old)}x, expected once")
open(p, "w", encoding="utf-8", newline="\n").write(s.replace(old, new))
print("turnip-q2-syncmerge: patched wsi_common_drm.c")
