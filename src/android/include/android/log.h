#pragma once
struct __android_log_message;
typedef void (*__android_logger_function)(const struct __android_log_message *);
void __android_log_set_logger(__android_logger_function logger);
void __android_log_stderr_logger(const struct __android_log_message *message);
