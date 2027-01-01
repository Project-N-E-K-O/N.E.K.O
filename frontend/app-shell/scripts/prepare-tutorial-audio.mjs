import { execFileSync } from 'node:child_process';

// The platform build scripts already prepare the voices. Docker's Node stage
// only compiles the frontend. Its runtime stage unpacks the voices separately.
if (process.env.NEKO_TUTORIAL_AUDIO_READY !== '1') {
    execFileSync('uv', ['run', '--no-sync', 'python', '-I', '-X', 'utf8', 'scripts/tutorial_audio.py'], {
        cwd: new URL('../../../', import.meta.url),
        stdio: 'inherit',
    });
}
