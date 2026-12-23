# Try a change on the test copy

**Once:** get the code and switch to the `testing` branch.

```
git clone https://github.com/sstagg/Magellon.git
cd Magellon
git switch testing
```

**Each time:**

1. Open Claude Code or Codex in the `Magellon` folder and ask for the change.
   It already knows the rules (they're in `AGENTS.md`).
2. When it's done, tell it: **"commit and push to testing"**.
3. Wait about 10 minutes while the server rebuilds the test copy
   (sometimes up to 45, when it has to rebuild everything from scratch).
4. On your computer, run:

   ```
   ssh -L 18080:localhost:18080 <your-fsu-id>@f17-krios-gpu-13.rcc.fsu.edu
   ```

   Open **http://localhost:18080** and sign in as usual. You'll see a yellow
   **TEST COPY** label next to "Magellon".
5. Works? Tell Puneeth, and he'll put it on the live site.
   Doesn't work? Tell Claude what's wrong and go back to step 2.

The test copy can't change anything on the live site, so try whatever you like.

More details: [Docker/test/README.md](../Docker/test/README.md).
