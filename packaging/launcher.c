// RAM Health.app's executable: run Contents/Resources/launcher.sh with bash.
// A shell script as the executable makes macOS on Apple Silicon ask for Rosetta (it cannot tell the script's
// architecture), so the app needs this small native binary.
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(void) {
    char exe[PATH_MAX], real[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || !realpath(exe, real)) {
        fprintf(stderr, "ram-health: cannot find its own path\n");
        return 1;
    }
    snprintf(script, sizeof script, "%s/../Resources/launcher.sh", dirname(real));  // from Contents/MacOS
    execl("/bin/bash", "bash", script, (char *)NULL);
    perror("ram-health: /bin/bash");
    return 1;
}
