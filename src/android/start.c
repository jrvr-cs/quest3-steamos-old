int main(int argc, char **argv);
__attribute__((naked, noreturn)) void _start(void)
{
	__asm__ volatile("mov x29, #0\nmov x30, #0\nldr x0, [sp]\nadd x1, sp, #8\nbl main\nbl exit\n");
}
