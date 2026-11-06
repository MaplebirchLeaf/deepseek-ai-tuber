"""Identity parsing is exact, bounded and independent of Wine/platform data."""
import subprocess
from pathlib import Path


def test_native_decimal_identity_is_exact_and_never_guesses(tmp_path):
    header=Path(__file__).resolve().parents[1]/'visible_viewer_uid.h'
    source=tmp_path/'uid.c'
    source.write_text('#define VISIBLE_UID_POLICY_TEST\n#include "'+str(header)+'"\n'
        '#include <assert.h>\n#include <string.h>\n#include <stddef.h>\n'
        'int main(void) {\nchar out[21];\n'
        'unsigned short big[]={49,56,52,52,54,55,52,52,48,55,51,55,48,57,53,53,49,54,49,53};\n'
        'assert(visible_uid_decimal(big,20,out));\n'
        'assert(!strcmp(out,"18446744073709551615"));\n'
        'unsigned short zeros[]={48,48,49,50};\n'
        'assert(visible_uid_decimal(zeros,4,out)); assert(!strcmp(out,"12"));\n'
        'assert(!visible_uid_decimal(zeros,2,out)); assert(!*out);\n'
        'unsigned short wrong[]={49,46,50},wide[]={0xff11},minus[]={45,49};\n'
        'assert(!visible_uid_decimal(wrong,3,out)); assert(!*out);\n'
        'assert(!visible_uid_decimal(wide,1,out)); assert(!*out);\n'
        'assert(!visible_uid_decimal(minus,2,out)); assert(!*out);\n'
        'assert(!visible_uid_decimal(big,21,out)); assert(!*out);\n'
        'assert(!visible_uid_decimal(NULL,0,out)); assert(!*out); return 0; }\n')
    executable=tmp_path/'uid'
    subprocess.run(['cc','-std=c11','-Wall','-Wextra','-Werror',str(source),'-o',str(executable)],check=True)
    subprocess.run([str(executable)],check=True)


def test_native_sender_anchor_com_contract_and_cleanup(tmp_path):
    source=Path(__file__).with_name('fixtures')/'visible_uid_harness.c'
    executable=tmp_path/'uid-com'
    subprocess.run(['cc','-std=c11','-Wall','-Wextra','-Werror',str(source),'-o',str(executable)],check=True)
    subprocess.run([str(executable)],check=True)
