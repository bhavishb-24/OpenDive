/* OpenDive.app's main executable.
 *
 * It runs Python inside its own process instead of starting one, so macOS sees a single app called OpenDive: the
 * Screen Recording, Accessibility and Microphone permissions belong to it, not to every Python script on the Mac.
 *
 * Nothing that changes with an update lives in the bundle. macOS ties permissions to the exact signed bundle, so
 * updating the code in Application Support keeps them, while replacing the app would ask for them again.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <limits.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int fail(const char *why) {
    fprintf(stderr, "OpenDive: %s\n", why);
    CFStringRef msg = CFStringCreateWithFormat(NULL, NULL, CFSTR("%s\n\nRun install-mac.sh again to repair OpenDive."), why);
    CFUserNotificationDisplayAlert(0, kCFUserNotificationStopAlertLevel, NULL, NULL, NULL,
                                   CFSTR("OpenDive could not start"), msg, CFSTR("OK"), NULL, NULL, NULL);
    return 1;
}

int main(int argc, char **argv) {
    const char *home = getenv("HOME");
    if (!home) {
        struct passwd *pw = getpwuid(getuid());
        home = pw ? pw->pw_dir : "";
    }
    char python[PATH_MAX], conf[PATH_MAX], lib[PATH_MAX] = "";
    const char *support = "Library/Application Support/OpenDive";
    snprintf(python, sizeof python, "%s/%s/venv/bin/python3", home, support);
    snprintf(conf, sizeof conf, "%s/%s/libpython", home, support);   /* one line: path of the Python library */

    FILE *f = fopen(conf, "r");
    if (!f || !fgets(lib, sizeof lib, f)) return fail("Its Python runtime is not installed.");
    fclose(f);
    lib[strcspn(lib, "\n")] = 0;
    if (access(python, X_OK) != 0) return fail("Its Python environment is missing.");
    void *h = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    if (!h) return fail(dlerror());
    int (*py_main)(int, char **) = (int (*)(int, char **))dlsym(h, "Py_BytesMain");
    if (!py_main) return fail("The Python library is not usable.");

    char **args = calloc((size_t)argc + 3, sizeof *args);
    if (!args) return 1;
    args[0] = python;                                  /* makes Python use the venv */
    args[1] = "-m";
    args[2] = "opendive";
    for (int i = 1; i < argc; i++) args[i + 2] = argv[i];
    setenv("__PYVENV_LAUNCHER__", python, 1);          /* the same, for framework builds (Homebrew, python.org) */
    return py_main(argc + 2, args);
}
