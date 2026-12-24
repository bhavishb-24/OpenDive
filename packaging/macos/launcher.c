/* OpenDive.app's main executable.
 *
 * It runs Python inside its own process instead of starting one, so macOS sees a single app called OpenDive: the
 * Screen Recording, Accessibility and Microphone permissions belong to it, not to every Python script on the Mac.
 *
 * Two kinds of app share this launcher:
 *   - the download (build_dmg.sh) carries its own Python in Contents/Resources/python
 *   - install-mac.sh keeps Python and the code in Application Support, so an update does not change the signed bundle
 *     and macOS keeps the permissions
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
    CFStringRef msg = CFStringCreateWithFormat(NULL, NULL, CFSTR("%s\n\nPlease install OpenDive again."), why);
    CFUserNotificationDisplayAlert(0, kCFUserNotificationStopAlertLevel, NULL, NULL, NULL,
                                   CFSTR("OpenDive could not start"), msg, CFSTR("OK"), NULL, NULL, NULL);
    return 1;
}

/* Contents/Resources/python of this app; false when it has none. */
static bool bundled(char *python, char *lib) {
    char res[PATH_MAX];
    CFURLRef url = CFBundleCopyResourcesDirectoryURL(CFBundleGetMainBundle());
    bool ok = url && CFURLGetFileSystemRepresentation(url, true, (UInt8 *)res, sizeof res);
    if (url) CFRelease(url);
    if (!ok || snprintf(python, PATH_MAX, "%s/python/bin/python3", res) >= PATH_MAX ||
        snprintf(lib, PATH_MAX, "%s/python/lib/libpython3.dylib", res) >= PATH_MAX)
        return false;
    return access(python, X_OK) == 0;
}

int main(int argc, char **argv) {
    char python[PATH_MAX], lib[PATH_MAX] = "";
    if (bundled(python, lib)) {
        /* the signature covers every file in the app, so nothing may be written into it; and no other Python's settings */
        setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
        setenv("PYTHONNOUSERSITE", "1", 1);
        setenv("PYTHONSAFEPATH", "1", 1);              /* never load code from the folder it was started in */
        unsetenv("PYTHONHOME");
        unsetenv("PYTHONPATH");
    } else {
        const char *home = getenv("HOME");
        if (!home) {
            struct passwd *pw = getpwuid(getuid());
            home = pw ? pw->pw_dir : "";
        }
        char conf[PATH_MAX];
        const char *support = "Library/Application Support/OpenDive";
        snprintf(python, sizeof python, "%s/%s/venv/bin/python3", home, support);
        snprintf(conf, sizeof conf, "%s/%s/libpython", home, support);   /* one line: path of the Python library */
        FILE *f = fopen(conf, "r");
        if (!f || !fgets(lib, sizeof lib, f)) return fail("Its Python runtime is not installed.");
        fclose(f);
        lib[strcspn(lib, "\n")] = 0;
        if (access(python, X_OK) != 0) return fail("Its Python environment is missing.");
        setenv("__PYVENV_LAUNCHER__", python, 1);      /* use the venv, also with framework builds (Homebrew, python.org) */
    }
    void *h = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    if (!h) return fail(dlerror());
    int (*py_main)(int, char **) = (int (*)(int, char **))dlsym(h, "Py_BytesMain");
    if (!py_main) return fail("The Python library is not usable.");

    char **args = calloc((size_t)argc + 3, sizeof *args);
    if (!args) return 1;
    args[0] = python;                                  /* tells Python where it lives */
    args[1] = "-m";
    args[2] = "opendive";
    for (int i = 1; i < argc; i++) args[i + 2] = argv[i];
    return py_main(argc + 2, args);
}
