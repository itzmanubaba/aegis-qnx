/*
 * Standalone driver: runs a libFuzzer harness over files / directories without libFuzzer
 * (gcc or clang + ASan/UBSan). Used by the replay regression tests (host_sim/tests/test_fuzz_*.py)
 * so they need no clang. Exit status: 0 = every input ran clean; abort/sanitizer -> non-zero.
 */
#include <dirent.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);

static int run_file(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); return 1; }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc(n > 0 ? (size_t)n : 1);
    size_t got = fread(buf, 1, (size_t)(n > 0 ? n : 0), f);
    fclose(f);
    LLVMFuzzerTestOneInput(buf, got);
    free(buf);
    return 0;
}

/* An oracle or sanitizer abort() must not produce a core dump (apport costs ~1 s per crash). */
static void on_abort(int sig) { (void)sig; _exit(134); }

int main(int argc, char **argv) {
    struct rlimit nocore = {0, 0};
    setrlimit(RLIMIT_CORE, &nocore);
    signal(SIGABRT, on_abort);
    int ran = 0;
    for (int i = 1; i < argc; ++i) {
        struct stat st;
        if (stat(argv[i], &st) != 0) { perror(argv[i]); return 2; }
        if (S_ISDIR(st.st_mode)) {
            DIR *d = opendir(argv[i]);
            struct dirent *e;
            while (d && (e = readdir(d))) {
                if (e->d_name[0] == '.') continue;
                char p[4096];
                snprintf(p, sizeof(p), "%s/%s", argv[i], e->d_name);
                if (run_file(p)) return 2;
                ran++;
            }
            if (d) closedir(d);
        } else {
            if (run_file(argv[i])) return 2;
            ran++;
        }
    }
    fprintf(stderr, "replay: %d input(s) ran clean\n", ran);
    return 0;
}
