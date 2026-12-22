// Program entry for Android, normally supplied by the NDK's crtbegin_dynamic.o.
typedef void (*Fn)(void);
int main(int, char **, char **);
void __libc_init(void *, void (*)(void), int (*)(int, char **, char **), void *);

__attribute__((used, visibility("hidden"))) void start_c(void *sp) {
    static Fn none[3][2] = {{(Fn)-1, 0}, {(Fn)-1, 0}, {(Fn)-1, 0}};   // constructors, destructors
    static void *arrays[4] = {none[0], none[1], none[2], 0};
    __libc_init(sp, 0, main, arrays);
}

__asm__(".text\n.globl _start\n.type _start,%function\n"
        "_start:\n bti j\n mov x29, #0\n mov x30, #0\n mov x0, sp\n b start_c\n");
