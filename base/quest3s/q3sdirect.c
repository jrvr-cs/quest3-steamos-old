// VK_LAYER_Q3S_direct: gamescope's finished picture goes straight to the lens warp (Quest 3S desktop).
//
// gamescope runs as a window on Xvfb, which has no GPU: the CPU copies each picture out of the GPU, into Xvfb, and
// q3sgpuwarp copies it back into the GPU.  This layer gives gamescope swapchain images whose memory q3sgpuwarp has open
// too, so a picture only takes a message.  q3sgpuwarp decides when: with a window above gamescope's, or with the window on
// the PC open, Xvfb needs the picture, and it goes through the real swapchain as before.
//
// /run/q3s-pictures.sock, one message per packet:
//   to q3sgpuwarp:    B images width height pitch offset modifier window   (with one dma-buf per image)
//                     F image id          a finished picture
//   from q3sgpuwarp:  M 1 | M 0           take pictures this way | the old way (it lets go of all images)
//                     R image             done with this image
//                     S id                this picture is on the screen
//
// shortcut: only for gamescope 3.16: one swapchain, presents without semaphores.  More: when another program needs it.
// Freestanding like image/src/layer/q2vrdisplay.c; how to build it: docs/BUILDING.md
#include <stddef.h>
#include <stdint.h>
#include <stdarg.h>
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>

typedef struct { _Alignas(16) unsigned char b[64]; } qmutex, qcond;   // all zero is a valid one in glibc
struct ts { long s, ns; };
struct iov { void *base; size_t len; };
struct msg { void *name; unsigned namelen; struct iov *iov; size_t iovlen; void *control; size_t controllen; int flags; };
extern void *memcpy(void *, const void *, size_t); extern void *memset(void *, int, size_t); extern int strcmp(const char *, const char *);
extern int vsnprintf(char *, size_t, const char *, va_list); extern int snprintf(char *, size_t, const char *, ...);
extern long write(int, const void *, size_t); extern long read(int, void *, size_t); extern int close(int);
extern int socket(int, int, int); extern int connect(int, const void *, unsigned); extern int shutdown(int, int);
extern long send(int, const void *, size_t, int); extern long sendmsg(int, const struct msg *, int);
extern int clock_gettime(int, struct ts *); extern int nanosleep(const struct ts *, struct ts *);
extern int pthread_create(unsigned long *, const void *, void *(*)(void *), void *);
extern int pthread_mutex_lock(qmutex *); extern int pthread_mutex_unlock(qmutex *);
extern int pthread_cond_wait(qcond *, qmutex *); extern int pthread_cond_timedwait(qcond *, qmutex *, const struct ts *); extern int pthread_cond_broadcast(qcond *);

#define N 4                                               // gamescope draws one, one is on the screen, one waits, one is free
#define LINEAR 0ull
#define UBWC 0x0500000000000001ull                        // Qualcomm's compressed layout
#define NOSIGNAL 0x4000
enum { FREE, HELD, SENT };                                // whose image it is: nobody's, gamescope's, q3sgpuwarp's

#define DEVICE_FUNCTIONS(F) F(CreateSwapchainKHR) F(DestroySwapchainKHR) F(GetSwapchainImagesKHR) F(AcquireNextImageKHR) F(QueuePresentKHR) \
	F(WaitForPresentKHR) F(GetDeviceQueue) F(QueueSubmit) F(CreateFence) F(DestroyFence) F(WaitForFences) F(ResetFences) \
	F(CreateImage) F(DestroyImage) F(GetImageMemoryRequirements) F(GetImageSubresourceLayout) F(GetImageDrmFormatModifierPropertiesEXT) \
	F(AllocateMemory) F(FreeMemory) F(BindImageMemory) F(GetMemoryFdKHR) F(CreateCommandPool) F(DestroyCommandPool) \
	F(AllocateCommandBuffers) F(BeginCommandBuffer) F(EndCommandBuffer) F(CmdPipelineBarrier) F(CmdCopyImage)
#define F(x) static PFN_vk##x n##x;
DEVICE_FUNCTIONS(F)
#undef F
static PFN_vkGetInstanceProcAddr gipa; static PFN_vkGetDeviceProcAddr gdpa;
static VkInstance inst; static VkPhysicalDevice pd; static VkDevice dev; static VkQueue queue; static uint32_t family;
static unsigned long window;                              // gamescope's window on Xvfb

static VkSwapchainKHR chain;                              // the real one, whose handle gamescope has; 0: this layer stays out of the way
static VkImage real[8], img[N]; static VkDeviceMemory mem[N]; static int fd[N];
static VkExtent2D ext; static VkSubresourceLayout lay; static uint64_t modifier;
static VkCommandPool pool; static VkCommandBuffer cmd; static VkFence fence;

static qmutex m; static qcond c;                          // for all below
static int state[N], sock = -1, direct, running; static uint64_t shown, sent[64];

static void note(const char *fmt, ...)
{
	char b[300]; va_list ap; va_start(ap, fmt); int n = vsnprintf(b, sizeof b - 1, fmt, ap); va_end(ap);
	if (n > (int)sizeof b - 2) n = sizeof b - 2;
	b[n++] = '\n'; write(2, "q3sdirect: ", 11); write(2, b, n);
}
static struct ts in_ns(uint64_t ns)
{
	struct ts t; clock_gettime(0, &t); ns += t.ns; t.s += ns / 1000000000; t.ns = ns % 1000000000; return t;
}
static uint64_t number(const char *s) { uint64_t v = 0; while (*s >= '0' && *s <= '9') v = v * 10 + (*s++ - '0'); return v; }

// ---- the connection to q3sgpuwarp ----
static int offer(int s)   // tell it about the images
{
	char text[160]; struct { size_t len; int level, type, fds[N]; } cm = { 16 + 4 * N, 1 /*SOL_SOCKET*/, 1 /*SCM_RIGHTS*/, { 0 } };
	int n = snprintf(text, sizeof text, "B %d %u %u %llu %llu %llu %lu", N, ext.width, ext.height, (unsigned long long)lay.rowPitch,
	                 (unsigned long long)lay.offset, (unsigned long long)modifier, window);
	memcpy(cm.fds, fd, sizeof fd);
	struct iov v = { text, n }; struct msg ms = { 0, 0, &v, 1, &cm, sizeof cm, 0 };
	return sendmsg(s, &ms, NOSIGNAL) == n;
}
static void *talk(void *arg)
{
	(void)arg;
	for (;;) {
		struct { unsigned short family; char path[108]; } a = { 1, "/run/q3s-pictures.sock" };
		int s = socket(1, 5 /*SOCK_SEQPACKET*/ | 02000000, 0), ok = !connect(s, &a, sizeof a);
		pthread_mutex_lock(&m);
		while (!chain) pthread_cond_wait(&c, &m);
		if (ok && offer(s)) sock = s;
		pthread_mutex_unlock(&m);
		char b[64]; long n;
		while (sock == s && (n = read(s, b, sizeof b - 1)) > 2) {
			b[n] = 0; uint64_t v = number(b + 2);
			pthread_mutex_lock(&m);
			if (b[0] == 'M') {
				if (direct != (int)v) note("%s", v ? "pictures go straight to the lens warp" : "pictures go to Xvfb");
				direct = (int)v;
				for (int i = 0; !v && i < N; i++) if (state[i] == SENT) state[i] = FREE;
			}
			else if (b[0] == 'R' && v < N && state[v] == SENT) state[v] = FREE;
			else if (b[0] == 'S') shown = v;
			pthread_cond_broadcast(&c); pthread_mutex_unlock(&m);
		}
		pthread_mutex_lock(&m);
		sock = -1; direct = 0;
		for (int i = 0; i < N; i++) if (state[i] == SENT) state[i] = FREE;
		pthread_cond_broadcast(&c); pthread_mutex_unlock(&m);
		close(s);
		nanosleep(&(struct ts){ 1, 0 }, 0);   // q3sgpuwarp is not there yet, or starts again
	}
	return 0;
}

// ---- the images ----
static int can(uint64_t mod, const VkSwapchainCreateInfoKHR *ci, const VkImageFormatListCreateInfo *views)
{
	PFN_vkGetPhysicalDeviceImageFormatProperties2 ask = (void *)gipa(inst, "vkGetPhysicalDeviceImageFormatProperties2");
	VkPhysicalDeviceImageDrmFormatModifierInfoEXT mi = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_DRM_FORMAT_MODIFIER_INFO_EXT, views, mod, VK_SHARING_MODE_EXCLUSIVE, 0, 0 };
	VkPhysicalDeviceExternalImageFormatInfo ei = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO, &mi, VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
	VkPhysicalDeviceImageFormatInfo2 fi = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2, &ei, ci->imageFormat, VK_IMAGE_TYPE_2D,
		VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT, ci->imageUsage, VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT | VK_IMAGE_CREATE_EXTENDED_USAGE_BIT };
	VkImageFormatProperties2 fp = { VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2 };
	return ask && ask(pd, &fi, &fp) == VK_SUCCESS;
}
static void drop_images(void)
{
	for (int i = 0; i < N; i++) {
		if (img[i]) nDestroyImage(dev, img[i], 0);
		if (mem[i]) nFreeMemory(dev, mem[i], 0);
		if (fd[i] > 0) close(fd[i]);
		img[i] = 0; mem[i] = 0; fd[i] = 0;
	}
	if (pool) nDestroyCommandPool(dev, pool, 0);
	if (fence) nDestroyFence(dev, fence, 0);
	pool = 0; fence = 0;
}
static const char *make_images(const VkSwapchainCreateInfoKHR *ci)   // -> what went wrong, or 0
{
	const VkImageFormatListCreateInfo *l = ci->pNext;
	while (l && l->sType != VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO) l = l->pNext;
	if (!l || ci->imageFormat != VK_FORMAT_B8G8R8A8_UNORM || ci->imageArrayLayers != 1) return "another picture format";
	if (!window || !queue || !nGetMemoryFdKHR || !nGetImageDrmFormatModifierPropertiesEXT) return "window, queue or functions missing";
	VkImageFormatListCreateInfo views = *l; views.pNext = 0;
	uint64_t mods[2]; uint32_t nm = 0;
	if (can(UBWC, ci, &views)) mods[nm++] = UBWC;
	if (can(LINEAR, ci, &views)) mods[nm++] = LINEAR;
	if (!nm) return "no layout to share";
	ext = ci->imageExtent;
	for (int i = 0; i < N; i++) {
		VkImageDrmFormatModifierListCreateInfoEXT ml = { VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_LIST_CREATE_INFO_EXT, &views, nm, mods };
		VkExternalMemoryImageCreateInfo em = { VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO, &ml, VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
		VkImageCreateInfo ii = { VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, &em, VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT | VK_IMAGE_CREATE_EXTENDED_USAGE_BIT, VK_IMAGE_TYPE_2D,
			ci->imageFormat, { ext.width, ext.height, 1 }, 1, 1, VK_SAMPLE_COUNT_1_BIT, VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT, ci->imageUsage };
		if (nCreateImage(dev, &ii, 0, &img[i])) return "making an image";
		VkMemoryRequirements r; nGetImageMemoryRequirements(dev, img[i], &r);
		VkMemoryDedicatedAllocateInfo de = { VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, 0, img[i] };
		VkExportMemoryAllocateInfo ex = { VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO, &de, VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
		VkMemoryAllocateInfo ai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, &ex, r.size, (uint32_t)__builtin_ctz(r.memoryTypeBits) };   // its first type is the GPU's own memory
		if (nAllocateMemory(dev, &ai, 0, &mem[i]) || nBindImageMemory(dev, img[i], mem[i], 0)) return "its memory";
		VkMemoryGetFdInfoKHR gi = { VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR, 0, mem[i], VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
		if (nGetMemoryFdKHR(dev, &gi, &fd[i])) return "sharing its memory";
	}
	VkImageDrmFormatModifierPropertiesEXT mp = { VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_PROPERTIES_EXT };
	nGetImageDrmFormatModifierPropertiesEXT(dev, img[0], &mp); modifier = mp.drmFormatModifier;
	nGetImageSubresourceLayout(dev, img[0], &(VkImageSubresource){ VK_IMAGE_ASPECT_MEMORY_PLANE_0_BIT_EXT }, &lay);
	VkCommandPoolCreateInfo pi = { VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, 0, VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, family };
	VkFenceCreateInfo fi = { VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
	if (nCreateCommandPool(dev, &pi, 0, &pool) || nCreateFence(dev, &fi, 0, &fence)) return "command pool or fence";
	VkCommandBufferAllocateInfo ca = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, 0, pool, VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1 };
	return nAllocateCommandBuffers(dev, &ca, &cmd) ? "command buffer" : 0;
}

// ---- what gamescope calls ----
static VKAPI_ATTR VkResult VKAPI_CALL q_CreateSwapchainKHR(VkDevice d, const VkSwapchainCreateInfoKHR *ci, const VkAllocationCallbacks *a, VkSwapchainKHR *out)
{
	VkSwapchainCreateInfoKHR i = *ci; i.imageUsage |= VK_IMAGE_USAGE_TRANSFER_DST_BIT;
	VkResult r = nCreateSwapchainKHR(d, &i, a, out); if (r) return r;
	uint32_t n = 8; const char *bad = chain ? "a second window" : nGetSwapchainImagesKHR(d, *out, &n, real) ? "too many images" : make_images(ci);
	if (bad) { note("not used: %s", bad); if (!chain) drop_images(); return r; }
	note("%u images of %ux%u, %s", N, ext.width, ext.height, modifier == UBWC ? "compressed" : "linear");
	pthread_mutex_lock(&m);
	memset(state, 0, sizeof state); memset(sent, 0, sizeof sent); chain = *out;
	pthread_cond_broadcast(&c); pthread_mutex_unlock(&m);
	unsigned long t; if (!running) running = !pthread_create(&t, 0, talk, 0);
	return r;
}
static VKAPI_ATTR void VKAPI_CALL q_DestroySwapchainKHR(VkDevice d, VkSwapchainKHR s, const VkAllocationCallbacks *a)
{
	if (s && s == chain) {
		pthread_mutex_lock(&m);
		chain = 0; if (sock >= 0) shutdown(sock, 2);
		while (sock >= 0) pthread_cond_wait(&c, &m);
		pthread_mutex_unlock(&m);
		drop_images();
	}
	nDestroySwapchainKHR(d, s, a);
}
static VKAPI_ATTR VkResult VKAPI_CALL q_GetSwapchainImagesKHR(VkDevice d, VkSwapchainKHR s, uint32_t *n, VkImage *out)
{
	if (!s || s != chain) return nGetSwapchainImagesKHR(d, s, n, out);
	if (out) { if (*n > N) *n = N; memcpy(out, img, *n * sizeof *img); return *n < N ? VK_INCOMPLETE : VK_SUCCESS; }
	*n = N; return VK_SUCCESS;
}
static VKAPI_ATTR VkResult VKAPI_CALL q_AcquireNextImageKHR(VkDevice d, VkSwapchainKHR s, uint64_t timeout, VkSemaphore sem, VkFence f, uint32_t *index)
{
	if (!s || s != chain) return nAcquireNextImageKHR(d, s, timeout, sem, f, index);
	int k = 0;
	pthread_mutex_lock(&m);
	for (;;) {
		for (k = 0; k < N && state[k] != FREE; k++) ;
		if (k < N) break;
		struct ts t = in_ns(1000000000);
		if (pthread_cond_timedwait(&c, &m, &t) && sock >= 0) { note("no answer for 1 s"); shutdown(sock, 2); }   // then talk() frees all of them
	}
	state[k] = HELD; *index = k;
	pthread_mutex_unlock(&m);
	VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO }; si.signalSemaphoreCount = sem ? 1 : 0; si.pSignalSemaphores = &sem;
	return nQueueSubmit(queue, 1, &si, f);
}
static void barrier(VkImage im, VkAccessFlags from, VkAccessFlags to, VkImageLayout l0, VkImageLayout l1, VkPipelineStageFlags p0, VkPipelineStageFlags p1)
{
	VkImageMemoryBarrier b = { VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, 0, from, to, l0, l1, VK_QUEUE_FAMILY_IGNORED, VK_QUEUE_FAMILY_IGNORED, im,
		{ VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
	nCmdPipelineBarrier(cmd, p0, p1, 0, 0, 0, 0, 0, 1, &b);
}
static void finish(void) { nWaitForFences(dev, 1, &fence, 1, UINT64_MAX); nResetFences(dev, 1, &fence); }
static VkResult to_xvfb(VkQueue q, int k, const VkPresentInfoKHR *pi)
{
	uint32_t i; VkResult r = nAcquireNextImageKHR(dev, chain, UINT64_MAX, 0, fence, &i);
	if (r < 0) return r;
	finish();
	VkCommandBufferBeginInfo bi = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, 0, VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
	VkImageCopy whole = { { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, { 0 }, { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, { 0 }, { ext.width, ext.height, 1 } };
	const VkPipelineStageFlags all = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, copy = VK_PIPELINE_STAGE_TRANSFER_BIT;
	nBeginCommandBuffer(cmd, &bi);
	barrier(img[k], VK_ACCESS_MEMORY_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, all, copy);
	barrier(real[i], 0, VK_ACCESS_TRANSFER_WRITE_BIT, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, all, copy);
	nCmdCopyImage(cmd, img[k], VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, real[i], VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &whole);
	barrier(real[i], VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_MEMORY_READ_BIT, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, copy, all);
	nEndCommandBuffer(cmd);
	VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO }; si.commandBufferCount = 1; si.pCommandBuffers = &cmd;
	if ((r = nQueueSubmit(q, 1, &si, fence))) return r;
	VkPresentInfoKHR p = *pi; p.pSwapchains = &chain; p.pImageIndices = &i;
	r = nQueuePresentKHR(q, &p);
	finish();
	return r;
}
static VKAPI_ATTR VkResult VKAPI_CALL q_QueuePresentKHR(VkQueue q, const VkPresentInfoKHR *pi)
{
	if (pi->swapchainCount != 1 || !chain || pi->pSwapchains[0] != chain) return nQueuePresentKHR(q, pi);
	const VkPresentIdKHR *id = pi->pNext; int k = pi->pImageIndices[0], gone = 0; VkResult r = VK_SUCCESS;
	while (id && id->sType != VK_STRUCTURE_TYPE_PRESENT_ID_KHR) id = id->pNext;
	if (id && direct && !nQueueSubmit(q, 0, 0, fence)) {   // q3sgpuwarp's GPU work knows nothing of ours: wait until the picture is drawn
		finish();
		char b[64]; int n = snprintf(b, sizeof b, "F %d %llu", k, (unsigned long long)id->pPresentIds[0]);
		pthread_mutex_lock(&m);
		if (direct && send(sock, b, n, NOSIGNAL) == n) { gone = 1; state[k] = SENT; sent[id->pPresentIds[0] % 64] = id->pPresentIds[0]; }
		pthread_mutex_unlock(&m);
	}
	if (gone) return r;
	r = to_xvfb(q, k, pi);
	pthread_mutex_lock(&m); state[k] = FREE; pthread_cond_broadcast(&c); pthread_mutex_unlock(&m);
	return r;
}
static VKAPI_ATTR VkResult VKAPI_CALL q_WaitForPresentKHR(VkDevice d, VkSwapchainKHR s, uint64_t id, uint64_t timeout)
{
	pthread_mutex_lock(&m);
	int ours = s && s == chain && sent[id % 64] == id, late = 0;
	struct ts t = in_ns(timeout < 1000000000 ? timeout : 1000000000);
	while (ours && direct && shown < id && !late) late = pthread_cond_timedwait(&c, &m, &t);
	int wait = ours && direct && !late;
	pthread_mutex_unlock(&m);
	// gamescope aims its next picture just before the refresh after the one it hears of.  The lens warp still needs 3 to 7 ms
	// then, so pictures came right at a refresh and some missed it.  5 ms later they come 3 ms after one.
	if (wait) nanosleep(&(struct ts){ 0, 5000000 }, 0);
	return !ours ? nWaitForPresentKHR(d, s, id, timeout) : late ? VK_TIMEOUT : VK_SUCCESS;
}
static VKAPI_ATTR void VKAPI_CALL q_GetDeviceQueue(VkDevice d, uint32_t f, uint32_t i, VkQueue *q)
{
	nGetDeviceQueue(d, f, i, q);
	if (!queue) { queue = *q; family = f; }   // gamescope asks first for the one it draws and presents with
}
struct xlib_surface { VkStructureType sType; const void *pNext; VkFlags flags; void *dpy; unsigned long window; };
static VKAPI_ATTR VkResult VKAPI_CALL q_CreateXlibSurfaceKHR(VkInstance i, const struct xlib_surface *ci, const VkAllocationCallbacks *a, VkSurfaceKHR *out)
{
	window = ci->window;
	return ((VkResult (VKAPI_PTR *)(VkInstance, const void *, const VkAllocationCallbacks *, VkSurfaceKHR *))gipa(i, "vkCreateXlibSurfaceKHR"))(i, ci, a, out);
}

// ---- the loader ----
static VKAPI_ATTR VkResult VKAPI_CALL q_CreateInstance(const VkInstanceCreateInfo *ci, const VkAllocationCallbacks *a, VkInstance *out)
{
	VkLayerInstanceCreateInfo *l = (void *)ci->pNext;
	while (l && !(l->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO && l->function == VK_LAYER_LINK_INFO)) l = (void *)l->pNext;
	if (!l) return VK_ERROR_INITIALIZATION_FAILED;
	gipa = l->u.pLayerInfo->pfnNextGetInstanceProcAddr; l->u.pLayerInfo = l->u.pLayerInfo->pNext;
	VkResult r = ((PFN_vkCreateInstance)gipa(0, "vkCreateInstance"))(ci, a, out);
	if (!r) inst = *out;
	return r;
}
static VKAPI_ATTR VkResult VKAPI_CALL q_CreateDevice(VkPhysicalDevice p, const VkDeviceCreateInfo *ci, const VkAllocationCallbacks *a, VkDevice *out)
{
	VkLayerDeviceCreateInfo *l = (void *)ci->pNext;
	while (l && !(l->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO && l->function == VK_LAYER_LINK_INFO)) l = (void *)l->pNext;
	if (!l) return VK_ERROR_INITIALIZATION_FAILED;
	PFN_vkGetInstanceProcAddr g = l->u.pLayerInfo->pfnNextGetInstanceProcAddr; gdpa = l->u.pLayerInfo->pfnNextGetDeviceProcAddr;
	l->u.pLayerInfo = l->u.pLayerInfo->pNext;
	VkResult r = ((PFN_vkCreateDevice)g(inst, "vkCreateDevice"))(p, ci, a, out);
	if (r) return r;
	pd = p; dev = *out;
#define F(x) n##x = (PFN_vk##x)gdpa(dev, "vk" #x);
	DEVICE_FUNCTIONS(F)
#undef F
	return r;
}
static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL q_GetDeviceProcAddr(VkDevice d, const char *name)
{
#define H(x) if (!strcmp(name, "vk" #x)) return n##x ? (PFN_vkVoidFunction)q_##x : 0;
	H(CreateSwapchainKHR) H(DestroySwapchainKHR) H(GetSwapchainImagesKHR) H(AcquireNextImageKHR) H(QueuePresentKHR) H(WaitForPresentKHR) H(GetDeviceQueue)
#undef H
	return strcmp(name, "vkGetDeviceProcAddr") ? gdpa(d, name) : (PFN_vkVoidFunction)q_GetDeviceProcAddr;
}
static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL q_GetInstanceProcAddr(VkInstance i, const char *name)
{
	if (!strcmp(name, "vkGetInstanceProcAddr")) return (PFN_vkVoidFunction)q_GetInstanceProcAddr;
	if (!strcmp(name, "vkGetDeviceProcAddr")) return (PFN_vkVoidFunction)q_GetDeviceProcAddr;
	if (!strcmp(name, "vkCreateInstance")) return (PFN_vkVoidFunction)q_CreateInstance;
	if (!strcmp(name, "vkCreateDevice")) return (PFN_vkVoidFunction)q_CreateDevice;
	if (!i) return 0;
	PFN_vkVoidFunction f = gipa(i, name);
	return f && !strcmp(name, "vkCreateXlibSurfaceKHR") ? (PFN_vkVoidFunction)q_CreateXlibSurfaceKHR : f;
}
__attribute__((visibility("default"))) VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *v)
{
	if (v->loaderLayerInterfaceVersion > 2) v->loaderLayerInterfaceVersion = 2;
	v->pfnGetInstanceProcAddr = q_GetInstanceProcAddr; v->pfnGetDeviceProcAddr = q_GetDeviceProcAddr; v->pfnGetPhysicalDeviceProcAddr = 0;
	return VK_SUCCESS;
}
