struct loud {
	float in[2][2], out[2][2], peak, heat, turn;
};

#define LOUD_PEAK 0.25f
#define LOUD_HEAT 0.10f
#define LOUD_KNEE 0.125f
#define LOUD_LIFT 2.82f

static void loud(struct loud *l, short *pcm, int frames)
{
	const float b0 = 0.98347f, b1 = -1.96694f, b2 = 0.98347f, a1 = -1.96667f, a2 = 0.96722f;
	for (int n = 0; n < frames; n++) {
		float y[2], top = 0;
		for (int c = 0; c < 2; c++) {
			float x = pcm[2 * n + c] / 32768.0f;
			y[c] = b0 * x + b1 * l->in[c][0] + b2 * l->in[c][1] - a1 * l->out[c][0] - a2 * l->out[c][1];
			l->in[c][1] = l->in[c][0];
			l->in[c][0] = x;
			l->out[c][1] = l->out[c][0];
			l->out[c][0] = y[c];
			float size = y[c] < 0 ? -y[c] : y[c];
			if (size > top) top = size;
		}
		l->peak += (top - l->peak) * (top > l->peak ? 0.02f : 0.00014f);
		float gain = LOUD_LIFT * LOUD_PEAK;
		if (l->peak > LOUD_KNEE) gain *= __builtin_sqrtf(LOUD_KNEE / l->peak);
		if (l->turn < 0.01f) l->turn = 1;
		gain *= l->turn;
		float warm = 0;
		for (int c = 0; c < 2; c++) {
			y[c] *= gain;
			if (y[c] > LOUD_PEAK) y[c] = LOUD_PEAK;
			if (y[c] < -LOUD_PEAK) y[c] = -LOUD_PEAK;
			if (y[c] * y[c] > warm) warm = y[c] * y[c];
			pcm[2 * n + c] = y[c] * 32767.0f;
		}
		l->heat += (warm - l->heat) * 0.00001f;
		float want = l->heat > LOUD_HEAT * LOUD_HEAT ? LOUD_HEAT / __builtin_sqrtf(l->heat) : 1;
		l->turn += ((want < 1 ? l->turn * want : 1) - l->turn) * 0.00002f;
	}
}
