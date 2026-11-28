# Third-party notices

Token Radar itself is licensed under the GNU General Public License v3.0 or later (see `LICENSE`).

## GMGN agent skills (`.agents/skills/`)

The skill definitions in `.agents/skills/` come from <https://github.com/GMGNAI/gmgn-skills> and
remain under their original MIT license, reproduced below as that license requires. MIT is
compatible with the GPL.

```text
MIT License

Copyright (c) 2025 GMGN

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Python and Node dependencies

Dependencies are installed from PyPI / npm and keep their own licenses. All runtime dependencies
(FastAPI, aiogram, SQLAlchemy, httpx, pydantic, Alembic, uvicorn, redis, asyncpg, Pillow, pywebview)
use permissive licenses (MIT, BSD, Apache-2.0, HPND) that are compatible with GPL-3.0. The optional
`gmgn-cli` is a separate program that the app runs as a subprocess; it is not bundled in this repository.
