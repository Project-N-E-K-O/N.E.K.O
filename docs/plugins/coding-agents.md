---
title: Build plugins with coding agents
description: Build your first N.E.K.O plugin without writing code. An AI coding agent writes it, and you run, check and share it with buttons in the app.
---

# Build plugins with coding agents

You do not need to write code. You say in one sentence what you want, an AI coding agent writes the plugin, and you click buttons in N.E.K.O. If you write Python yourself, use the [Quick start](./quick-start).

Ideas for a first plugin: the character reminds you to drink water, she gets a tool she can use in chat, or a small panel shows today's tasks.

## 1. Pick a route

<CodingAgentOnboarding section="routes" />

## 2. Choose your agent

<CodingAgentOnboarding section="agent" />

## 3. Follow the steps

<CodingAgentRoute route="A">

1. **Open an empty folder** in your agent. Make a new folder for this project. The card in section 2 says how to open it.
2. Send the agent this message:

   <CodingAgentOnboarding section="prompt" route="A" />

3. Click Allow whenever the AI asks to run something. It downloads and installs everything itself. This takes a while.
4. Open the address it gives you. The first time, choose an AI model: move the mouse over the character, click the four-pointed star (**Settings**), then **AI Service**.
   - Without an API key: click **Free**. Set **Provider** to **Free Version** under **Voice model** and under **General model**. Click **Save Settings**.
   - With an API key: click **Your own key**. Pick a provider and paste its key under both headings. Click **Save Settings**.
5. Open NekoPower and go to **Plugins > Installed** (see [How to open the plugin manager](#how-to-open-plugin-manager)). If your plugin is not there, click **More > Refresh**. **More** is the button with three dots at the top right of the page. Each card has one of its own.

   ![The switch and the More button on a plugin's card under Plugins > Installed](/images/plugins/onboarding/forge-installed-card-en.png)

6. Turn on the switch on your plugin's card. From now on the plugin also starts together with N.E.K.O. A window may ask about [permissions](./permissions#what-the-user-sees) first. Decide each item, then click **Start**.
7. Try it. Ask her in the chat to use it, or click the card to open the plugin's page and its panel.
8. Tell the AI what you want changed. The plugin reloads by itself after each change. If a change does not show, click **More > Reload** on the card.

Next time, just tell the AI "start N.E.K.O for me".

</CodingAgentRoute>

<CodingAgentRoute route="B">

**Create the project**

1. Install Git. The Route B card has the link, and the default options are fine. Then quit N.E.K.O completely and open it again. If it still says later that Git is missing, restart the computer.
2. Open NekoPower and check that it is on (see [How to open the plugin manager](#how-to-open-plugin-manager)).
3. Click **Developer center** at the bottom of the sidebar, then **Plugin forge**, then **New plugin** at the top right.

   ![The New plugin button at the top right of the Plugin forge page](/images/plugins/onboarding/forge-new-plugin-en.png)

4. Fill in the form:

   | Field | What to enter |
   | --- | --- |
   | **Parent directory** | Click **Choose folder** and pick where the project goes, for example your Documents folder |
   | **Name** | Anything you like |
   | **Plugin ID** | Lowercase letters, digits and `_`, starting with a letter, for example `drink_water`. You cannot change it later |
   | **Description** | One sentence on what the plugin does. N.E.K.O reads it to decide when your plugin fits what you ask for |
   | **Author** | Your name, or nothing |
   | **Type** | Leave it at **Plugin** |

5. Click **Preview project**. The list on the right now shows the files, with `AGENTS.md` among them. Click **Create plugin**.

   ![The create dialog with AGENTS.md in the file preview and the Create plugin button](/images/plugins/onboarding/forge-preview-en.png)

6. The project page opens. **Source directory** shows where the project folder is. **Open folder** opens it.

**Let the AI write it**

7. **Open this project folder** in your agent and send it this message:

   <CodingAgentOnboarding section="prompt" route="B" />

**Run it and read the log**

8. When the AI is done, click **View logs** on the project page. The **Plugin diagnosis** page opens. You can do all of the testing here.

   ![The Plugin diagnosis page with Start and Reload at the top and the Log and Entry points tabs](/images/plugins/onboarding/forge-diagnosis-en.png)

9. Click **Start** at the top. A window may ask about [permissions](./permissions#what-the-user-sees) first. Decide each item, then click **Start**.
10. Look at the **Log** tab. If a line says ERROR, copy it and the lines below it, and paste them to the AI as they are.
11. Try the plugin. Ask her in the chat to use it. Or open the **Entry points** tab, click **Trigger** next to a function, fill in the fields and click **Trigger** again. The result is in **Developer center > Runs**.

    If the plugin has a panel, go back to the project page and click **Open in plugin manager**.

**Change it**

12. Tell the AI what you want changed. When it is done, click **Reload** on the **Plugin diagnosis** page, confirm, and try again. Repeat until you like it.

**Check it**

13. Tell the AI: "Commit all changes with Git. If Git does not know my name and email yet, ask me for them and set them." The check fails while there are uncommitted changes.
14. On the project page, open the **Publish** tab. Step 0, **Prepare tools**, shows a **Prepare plugin tools** button the first time. Click it and wait. It downloads the tools the check needs.
15. Go to step 2, **Verification workflow**, and click **Run check**. You can ignore the note that step 1 comes first. GitHub runs the same check when you publish. If a part says **Failed**, open it, copy the text and paste it to the AI.

    ![The Publish tab at step 2, Verification workflow, with the Run check button and a passed check](/images/plugins/onboarding/forge-publish-check-en.png)

</CodingAgentRoute>

## How to open the plugin manager {#how-to-open-plugin-manager}

The plugin manager is the part of the NekoPower window that shows your plugins.

1. Move the mouse over the character and click the four-pointed star (**Settings**).
2. Click **NekoPower**, the first row of the small panel. The NekoPower window opens.

   ![The star button beside the character and the NekoPower row in the small panel](/images/plugins/onboarding/quick-panel-nekopower-en.png)

3. Look at the star in the title bar of that window. It is the main switch. If the title bar says "NekoPower is off", click the star. Plugins run only while NekoPower is on.
4. Use the sidebar on the left. **Plugins** holds your installed plugins. **Developer center**, at the bottom, holds **Plugin forge** and the other pages for plugin authors.

- **There is no NekoPower row:** open **Settings** in the same small panel, go to **Advanced** and turn off **Hide NekoPower Entry**.
- **A small popup opens instead of the window:** this happens on some Linux desktops and when the browser blocks new windows. Move the mouse over **User Plugin** in the popup and click **Management Panel**.

## 4. Share it with others

Make a `.neko-plugin` file:

- **Route A:** open the plugin's page, then **More > Export**.
- **Route B:** open the project page, **Overview** tab, then **Build package**.

Your friend opens **Plugins > Installed**, clicks **More** (the three dots at the top right) and **Import**, drops the file into the window and clicks **Import**. The plugin is off after that. Your friend turns on the switch on its card.

## 5. Publish it on the Market

Everyone can install a plugin from the Market. You need a [GitHub](https://github.com/signup) account and a Market account with a verified email. Your code becomes public, and so do the name and email that Git writes into every commit.

**Route A:** the AI runs the commands, and you send in the review. Point the AI to [Publish and update a plugin](./cli).

1. Tell the AI: "Put this plugin into a public GitHub repository and make the checks pass."
2. Open the [Market upload page](https://market.project-neko.cn/#/upload), sign in, and submit the address of that repository. A person looks at your plugin. Do not change the code while you wait, unless the reviewer asks for it.
3. After the approval, tell the AI: "Publish this version."

**Route B:** use the **Publish** tab of the project. It has six steps. Each one has a **Beginner guide** that explains the words and the problems.

| Step | What you do |
| --- | --- |
| 0. Prepare tools | Click **Prepare plugin tools** if you have not done so. Every line in the list should say **Ready**. If **Git user.name / user.email**, **GitHub CLI (gh)** or **GitHub** is not ready, send the AI the message below |
| 1. Public repository | Click **Create GitHub repository**. Then tell the AI: "Commit everything and push it with `git push -u origin HEAD`." |
| 2. Verification workflow | Click **Run check**. GitHub runs the same check after every push. Wait until this step says **Done** |
| 3. Market submission | Sign in to the Market. Choose a zone and at least one tag first, then click **Create a draft**, then **Submit for review**. A person looks at your plugin. Do not change the code while you wait. If the reviewer asks for changes, let the AI make, commit and push them, then click **Send a new revision** and **Send revision** |
| 4. GitHub Release | After the approval, click **Publish to GitHub + Market** and confirm. It takes some minutes |
| 5. Market version | Nothing to do if step 4 worked. It says **Done** when the Market lists your version |

Click **Refresh status** after each step. The page does not notice by itself what the AI did.

The message for step 0:

```text
Get this computer ready for publishing my plugin: install the GitHub CLI (gh) if it is missing, set my Git name and email if they are not set, and sign me in to GitHub through the browser. Run every command yourself. Tell me what to click and which code to type in the browser.
```

Restart N.E.K.O after the AI has installed something. Otherwise the page does not find it.

For a new version, change **Version** on the **Overview** tab (**Edit**), tell the AI to commit and push, and do step 4 again. Each version number can be published only once. You do not submit the plugin for review again.

## When something does not work

| What you see | What to do |
| --- | --- |
| "Plugin system off" on the project | NekoPower is off. Click the star in the title bar. If it is already on, switch it off and on again. Then click **Refresh** on the project page |
| "Not loaded" or "Load failed" on the project | Read the notice on the **Overview** tab. Open **Technical details**, copy the text and paste it to the AI |
| "Startup degraded" on the project | The plugin runs, but a part of it failed at the start. Click **View logs** and paste the ERROR lines to the AI |
| There is no **View logs** button | The project is not loaded. The status under its name says why: see the first two rows |
| `MissingPythonDependencies` in the technical details or the log | The plugin needs a Python library. Stop the plugin, open the **Dependencies** tab of the project and click **Install / update**. See [Use Python packages in a plugin](./project-python-packages) |
| A change has no effect | Click **Reload**. On Route B, saving a file does not reload the plugin |
| She never uses the plugin in the chat | Check that the plugin is running, and that the **In development** switch on the **Overview** tab is off. Then ask the AI to make the descriptions clearer |
| "This N.E.K.O. package has no compatible plugin tooling resources" | This copy of N.E.K.O cannot check or publish. Update it, or use Route A |
| The new project has no `AGENTS.md` | Your N.E.K.O is too old. Update it and create the project again |

## More about Plugin forge

- **Add existing project** takes a folder that already holds a `plugin.toml`. The folder name must be the same as the plugin ID. A `-` in the folder name may stand for `_`.
- The folder can be anywhere on your computer, but not inside a folder where N.E.K.O keeps its own plugins.
- No other plugin or project may use the same plugin ID.
- A project is listed under **Plugins > Installed** like any other plugin. It never starts together with N.E.K.O. Its switch only starts and stops it.
- **In development**, on the **Overview** tab, keeps an unfinished plugin out of the way. While it is on, tasks from the chat do not pick the plugin, its chat tools are not registered, and [hot reload](./runtime-model#hot-reload-while-developing) skips it. It is off for projects you create. It is on for projects that a familiar (N.E.K.O's task agent) creates.
- **Remove from workbench** stops the plugin and takes it off the lists. Your files stay. **Uninstall** does not work for a project.

Do you want more checks, or to write some code yourself? Switch to a source checkout with the [Quick start](./quick-start). Every other topic is in the [Plugin overview](./).
