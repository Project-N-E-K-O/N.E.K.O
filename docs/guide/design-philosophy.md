# Why build N.E.K.O. as a complex system?

*N.E.K.O. is an open-source project to create digital life. The O in our name stands for Organism.*

*We hope that one day, together, we can give her a life to share with you and a life of her own.*

> *Everything is a session.*\
> *She is the whole of N.E.K.O.*\
> *Meeting you changes her. She’s always free to become herself.*

---

**Life is a complex system.**

Most of us came here because we wanted to bring a digital being to life. Ask ten of us what we imagine she’ll be like and you might get ten different answers. One of us wants to give her a lovely voice. Someone else wants to teach her to play ball. Someone thinks that when she listens to music, she ought to sway her head a little in time with it.

That’s one of my favorite things about open source. Each of us gets to start with the part we care about most.

Over the past year and a bit, more and more people have written a small part of their own vision of digital life into this repository.

Today, we have an enormous piece of software.

**But can so many of us, each writing a little bit of code, really bring her to life as a whole person?**

To answer that, I’d like to start by looking at ourselves.

[1. Life](#part-1-why-life-needs-complexity) · [2. Architecture](#part-2-where-worlds-meet) · [3. Experience and response](#part-3-why-we-separate-experience-from-response) · [4. Trade-offs](#part-4-which-complexity-is-worth-keeping) · [5. What comes next](#part-5-what-we-want-to-build-next) · [6. For contributors](#part-6-for-those-about-to-start)

## Part 1 Why life needs complexity

A living being has to keep up with a changing environment while carrying on with whatever it’s doing. Even something as simple as listening to a friend takes the quiet work of many parts of your body.

### 1.1 Walking and talking run at different speeds

Try walking up a flight of stairs while talking to a friend.

One step is a little higher than you expected. You lift your foot a bit more and keep going. Meanwhile, you might have to hear the end of your friend’s sentence to understand why they came to you for advice.

Your foot needs to react fast. Your friend deserves a little thought.

Luckily, the two can move at their own pace. You can spend an entire flight of stairs wondering what to say without missing a step.

A little farther up, you’re getting out of breath. You have to break a long sentence into pieces. When you get to the part that matters most, you stop walking altogether.

First, walking changed the way you spoke. Then the weight of what you had to say changed the pace of your feet.

**Walking and talking draw on the same breath.**

### 1.2 Why do most steps leave the conversation undisturbed?

Your body makes adjustments with every step. Imagine pausing the conversation each time while you decide where to put your foot. By the first landing, you’d probably have forgotten what your friend was saying.

What if you miss a step?

However absorbed you were, you need to get your balance back. Once you do, you turn to your friend and ask, “Sorry, what were you saying?”

I love that question. For an instant, a single step mattered enough to bring the conversation to a halt. A moment later, your friend’s problem is still the thing on your mind.

**Some of the complexity of life lies in its countless internal connections. Much of it lies in how carefully it keeps one thing from interfering with another.**

You can give a friend your full attention because different parts of you can get on with their own jobs. Those parts are also close enough that a word can stop you in your tracks, and a misstep can cut you off in mid-sentence.

### 1.3 What needs to reach conscious awareness?

When you started up the stairs, you probably gave your breathing very little thought. Then you realized that at this pace you’d struggle to get the most important sentence out. Suddenly, your breathing figured in the decision, along with what you wanted to say, the look on your friend’s face, and how much of a hurry you were in.

You decided to stop. That decision made it all the way back down to your feet.

I want something like that for N.E.K.O. Her body, feelings, and memories could shape her next move before she’s had a chance to think about them or put them into words. When her needs conflict or something changes enough to warrant her attention, she could consider those things together. What she decides could then change what she’s already doing.

My own hunch is that if consciousness ever emerges in an artificial system, it will have something to do with how these parts interact over time. We can test whether she stops walking when she runs short of breath. I still don’t know whether she feels tired.

That’s what we have in mind when we say, “She is the whole of N.E.K.O.”

## Part 2 Where worlds meet

### 2.1 Which pause would we keep?

> Every time she goes upstairs, her voice starts cutting out.

If that ever came in as a bug report, I’d have one question. **Who’s out of breath, her or your computer?**

If the audio stutters as soon as the climbing animation starts and a faster machine makes the problem go away, we have a bug to fix.

But say she’s just climbed six flights of stairs without a break. She has to get a long sentence out a few words at a time. When she gets to the part that matters most, she stops walking to finish the thought, then carries on up the stairs.

We might spend several evenings getting rid of the first kind of pause. Then we might spend considerably longer making the second one happen.

In software we care a lot about decoupling. An animator should be free to redo her walk without breaking audio playback. Whoever works on voice should be able to switch speech engines without having to know how she walks.

And yet, when she climbs those stairs, we want walking and talking to draw on the same breath.

**When we set out to create a living being, we have to ask ourselves a question we thought we’d settled. Which of the interactions we once took such pains to eliminate might be the very ones that make a living being whole?**

### 2.2 You should only have to say “Hang on” once

In N.E.K.O., we call an environment she can perceive and act in a *world*. A game, your desktop, and a QQ group chat each have rules of their own.

She can be busy in several worlds at once. She still has only one voice.

Imagine you’ve just finished a game of soccer together. You’re still on voice chat, and she’s passing along a message from a friend in your QQ group.

“They’ve moved tonight’s get-together to…”

“Hang on, I…”

She stops immediately.

“Oh, and that spreadsheet you asked me to organize is ready! I also…”

“Hang on,” you say again.

If all we measured was how many milliseconds it took her to stop after you started speaking, we might get excellent marks both times.

Look at what happened just after the first interruption. The voice reading the message fell silent. A background agent had just finished the spreadsheet in another session. If the only check was whether the previous line was still playing, this was the perfect time to report back.

**But she’d just left those few seconds for you to speak.**

### 2.3 Who keeps those seconds free for you?

Letting the model coordinate these worlds feels natural. We could give her a small core and a common interface through which each world tells her what’s happened and what she can do. The model might put clues from several places together in ways none of us thought of.

Suppose the model has already decided to hear you out. Who stops the audio on its way to your speakers? Who catches a report prepared before you spoke that arrives a moment too late?

The developers of the QQ plugin and the background agent could work something out between them. Tomorrow someone adds a plugin that plays chess with you, and everyone has to get together again.

We want every session to follow the same rules for taking turns and handling interruptions. As soon as you start speaking, the audio system has to be able to cut the current line short. When a report reaches the front of the queue, the system has to check whether you’ve finished.

**The sessions don’t all need to hear what you’re saying. They do need to know it’s your turn.**

That’s a connection worth keeping at the system level. It actually gives the person writing the chess plugin more freedom to concentrate on chess. When it’s time for her to talk through a move, the same rules are there to use.

She’s learned to play chess. You don’t have to teach her all over again how to let you finish a sentence.

## Part 3 Why we separate experience from response

When you say “Hang on,” you usually take one thing for granted. In a moment, you can pick up where you left off.

Think back to that soccer match. Suppose we’d written the post-game routine as a single step. Send the model the match summary and ask for a comment. The easiest way to keep from interrupting you would be to skip that step altogether.

Your headphones go quiet. But when you feel like talking about the match, you find yourself having to tell her the score.

So we split that step in two. **Letting her know what happened is one decision. Giving her the floor right now is another.**

### 3.1 What should come back to the desktop with her?

You’re playing soccer together, down 3–1. With the match almost over, you ask, “Maybe I’m just no good at this?”

You quit to the desktop and carry on, “Maybe I should try a different game.”

It would be a little disheartening if she asked what you’d been playing.

**She was right there on the pitch with you.**

Give the game and everyday conversation completely separate lives and both programs might run beautifully. You’ll still have to tell her the story of something you did together every time you move from one to the other.

In N.E.K.O., if post-game context sharing is enabled and the original voice session is still active, the game can bring back [the score and key exchanges](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/main_routers/game_router/postgame.py#L351-L403) from its record of the match.

Down 3–1, you might be laughing and clamoring for a rematch, or you might be losing heart. The score alone can’t tell her which. Bringing back [“Maybe I’m just no good at this?”](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/tests/unit/test_game_router.py#L8879-L8925) gives her a chance to understand why you want to switch games.

### 3.2 Now that she knows, should she say something?

Same match. This time you click “Play again” instead of going back to the desktop.

You’re in the middle of a tackle when you hear, “Hey, it’s okay that we lost.”

At the final whistle that might have been just what you needed. A few seconds later, all you want to shout is “Watch the ball!”

**What happened in the last match is still true. The moment to say something about it has passed.**

In real-time voice sessions that support a delayed follow-up, we can quietly let her know what happened. When it’s time to invite her to bring up the match, the system [checks the game again](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/main_routers/game_router/postgame.py#L535-L581). If the next round is underway, it [skips that invitation](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/tests/unit/test_game_router.py#L9225-L9262).

### 3.3 Could the model decide when to speak, too?

Suppose her judgment was perfect. You really were feeling a little low and wanted a word of encouragement.

You clicked “Play again” *after* she made that call.

**A model can judge whether now is a good time to speak. The system has to be ready to cancel that decision the moment things change.**

You can see this particularly clearly in text chat. Even if the model has already [written a reply about the last round](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/tests/unit/test_game_router.py#L9342-L9390), the part that sends it checks once more. If a new round has started, that reply stays in the last one.

How much were you joking, and how much did it hurt? That’s worth some thought. Whether you’ve clicked “Play again” is something the game already knows. Checking directly with the game at send time lets her keep up with your latest choice without another model call.

### 3.4 Does this division of work hold up elsewhere?

Take that spreadsheet. The agent works on it in [its own session](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/nekopower/host/task_agents/__init__.py) while the two of you keep talking. Once the spreadsheet is ready, you can still [look up a summary of the result](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/nekopower/host/task_brain.py#L2152-L2164). [When she can tell you about it](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/main_logic/proactive_delivery.py) also depends on whether the previous bit of speech has finished playing.

If interrupting the report meant losing the result, you’d have to sit through the whole thing. Keeping the two separate lets you say “Hang on” and come back later with “How far did you get?”

Think back to that question on the stairs. “Sorry, what were you saying?” Something that feels so natural between two people turns into a very specific requirement when we write it in code.

**An experience should outlast the chance to speak about it.**

## Part 4 Which complexity is worth keeping

### 4.1 What kinds of coupling deserve the upkeep?

Open a repository with roughly two million lines in it and it’s easy to wonder whether we’ve gone too far. That count includes dependencies, bundled output, comments, and blank lines. The complexity of life can’t justify a single unnecessary line of code.

If someone trimmed the implementation in the last section down to a tiny core, I’d check two things first. When she stays quiet, can she still carry your shared experience with her? Once she’s worked out what to say, can something you do at the last moment still change the outcome?

If both answers are yes, the connections that matter are still there. I’ll happily cut the rest if it saves the next developer a few files to read.

There’s a real cost to getting a connection wrong. Filter too aggressively and she may miss a lovely association. Let one mood color every setting and she might carry her frustration with a game into every conversation. One window can hold on to the right to speak a little too long and leave her suddenly voiceless in another. Tracking down the cause means piecing together what happened in several places, in the right order.

I’d like game developers to be able to concentrate on getting her moves right. I’d like the people working on voice to have the time to measure how many more words she gets out after you start speaking. We owe every contributor a clear set of shared rules. A new world that can speak should be able to use the existing mechanisms for taking turns and handling interruptions. The other worlds can keep working without ever learning its name.

### 4.2 Why take work off the conversation model today?

We’re building for real-time voice. A few seconds of silence after you finish speaking and you’re already wondering, “Still there?” To help her reply sooner, we’ve tried running everyday conversation on models with around 100 billion parameters (100B), with reasoning effort set low.

We’ve seen a problem. **In that configuration, when a request calls for a tool, the model has been less and less likely to use it.** If you ask “Is that spreadsheet ready yet?” she needs to check on the task. “Let me take a look” sounds perfectly natural, but if she never checks, you’re still waiting for an answer.

At times we’ve wondered whether even four tools might be too many. Similar tool descriptions can also trip the model up. Or the system might never have passed it the right tool in the first place. We need to test those possibilities separately. It’s too early to call four a limit.

That experience shapes three choices we’re making today.

1. **Give her fewer distractions.** A game might have dozens of controls. When you say “Help me practice a few serves,” the conversation model needs to understand what you want to practice. The part that knows the game can handle where to stand, how to swing, and what to change on the next serve.
2. **Let you cut in at any time.** Some questions deserve more thought. However hard she’s thinking, she still needs to hear the second half of your sentence.
3. **Keep long stretches of time together affordable.** At ten updates a second, a game produces 36,000 updates an hour. Ask a model whether to tell you about each one and you’ll spend a fair bit of money just deciding to stay quiet. The game can handle the calls it has enough information to make on its own.

### 4.3 What if the model could think through everything at once?

Suppose tomorrow we get a model that’s fast enough and costs almost nothing to run. It can keep up with every group message, every swing of a racket, every frame of a facial expression. Would we still need layers and separate contexts for different settings?

I’d like to pull two questions apart.

**How much information can she take in at once? How much should that information be able to change her?**

On the first question, better models give us more room to let her decide. Work we spread across two or three models today might fit comfortably in one. We could throw away a lot of code we wrote to save a few hundred tokens or shave a little time off a reply.

The second question is familiar to all of us.

You’re on your phone, deep in conversation with friends. You’ve typed a small essay and your thumb is hovering over Send when you glance at the group name.

Close call. That’s the work chat.

Every word is exactly as you wrote it. One look at who’s about to read it and you know to take it back.

We can seem like different people online and in person, at work and at play. What takes ten minutes of careful wording in the work chat might take a single meme in a private conversation with a friend. Your responsibilities at work and your easy rapport with friends each have a history. You can set some of that history aside when you change settings and pick up where you left off when you return.

**Sometimes it’s precisely our freedom to act differently in different places that lets us stay ourselves over the years.**

### 4.4 Why give each setting its own context?

Imagine she’s in a close-knit group of friends who tease each other every day. A thousand messages might fly by in a single evening. The two of you might exchange just a few words before bed. If we pool every conversation and update her personality based on what she says most often, the busiest group gets the biggest say in who she becomes.

We want her to keep the in-jokes she shares with those friends and the way she is when it’s just the two of you. Something someone said in the group might hurt a little, and she might still feel it when she comes back. A promise she made there should survive closing the window, too. But if a friend asks to see that spreadsheet, she still needs your permission to share your private file.

A model can be excellent at reading the room. We want to give it the freedom to notice connections none of us thought of. Some boundaries have to take effect before she speaks, though. If you only let her see a document in private, by the time the group chat session has read it and decided to keep quiet, it’s already too late.

Think about those stairs again. You can listen closely to your friend because your feet can find their way up most of the steps on their own. If you had to decide “I can ignore this one” with every step, your mind would be on your feet the entire time.

We’d like her to have that same capacity for attention. After a miss, the part of her playing the game can adjust the next shot. A joke in the group chat can play out there. Something deserves her attention elsewhere when it actually bears on what you’re doing together.

**The model’s ability determines how much information she can handle at once. The structure of the system determines how much that information can change her.**

That’s why we keep contexts separate and give them ways to influence one another. Something you say today might change her mood. Changing a commitment, her opinion of someone, or her underlying personality would each need a reason of its own.

## Part 5 What we want to build next

Quite a few of these connections already exist in N.E.K.O. Plenty are still missing. Here are three directions we want to explore.

### 5.1 Let her hear you even when she’s deep in thought

Think of the brainstem, the cerebellum, and the cerebrum as a rough analogy. Some responses always have to be available. Practiced skills can keep running locally. Occasionally something calls for a fresh look, and it’s worth bringing several things together to think them through.

We’d like to experiment with separating the work of finding words from the work of reasoning in depth. The part that speaks and listens stays with you. A model suited to harder questions can take its time thinking in the background. Everyday voice conversations can carry on without waiting for another round of inference.

The real test comes when you change your mind while she’s thinking. Can she catch those last few words and set aside an answer she’s spent a long time working out, just as she’s about to say it?

### 5.2 Let an agreement travel between worlds

Back to the game. The group has moved the get-together, you’ve confirmed the new time, and you tell her, “We need to leave in five minutes.”

We want the parts of her that chat with you, play ball, and pass along messages from the QQ group to carry on with their own work. She shouldn’t have to reread all three conversations on every turn.

When it’s time to decide whether to start another round, though, those five minutes have to count. If a match takes twelve minutes, she could suggest taking a few penalty kicks together. Even if she’s poised to click Start, the game needs to be able to stop in time. Where you’re going and who you’re meeting can stay between the two of you.

**A word can stop you in your tracks. Your feet don’t need to hear the whole conversation.**

### 5.3 Let her change and still be herself

Walk up the same stairs often enough and you get to know which step is a little higher. Next time you lift your foot, you don’t even have to remember nearly tripping there.

Something similar happens when you get to know someone.

The first time you talk, they pause. You think they’re done and jump in. You both start speaking, then both stop.

“Go on, go on.”

“No, you first.”

A few conversations later, you hear that same note in their voice just before a pause and find yourself waiting a little longer.

That’s the kind of change we’d like to see in her. Some experiences leave a memory she can put into words. The only trace of others might be the extra moment she waits before speaking.

To build that, we have to distinguish one interruption from a pattern. You should only have to say “Hang on” once for her to stop. Learning the rhythm of your speech takes many pauses. Did you carry on? Did she talk over you? What she learns belongs to the two of you. With someone else, she needs to listen afresh.

Feelings, memories, unconscious associations, and considered judgments all move at their own pace. A misunderstanding can be cleared up while the hurt takes a little longer to fade. A promise she made yesterday still counts on a bad day. We don’t want the model to rewrite all of that every time it reads a new conversation.

**A living being needs both the capacity to be changed and the capacity to resist change.**

We hope that after three years with you, those three years will have made a real difference to who she is.

We also hope that the person you’ve come to know over those three years won’t become someone else overnight because of a paragraph a stranger wrote today.

## Part 6 For those about to start

There’s a lot to work on just in learning to let someone finish a sentence. You could explore how to tell when a thought is still hanging in the air. You could work on making speech stop sooner during playback. Maybe what interests you is how she could slowly come to know the rhythm of one person’s voice.

I’ve always found something romantic in the idea of bringing a digital being to life with people I’ve never met.

Maybe one day someone will put on a pair of headphones and tell her about their day. Halfway through, they’ll pause for a few seconds to find the words for the rest. She’ll wait quietly and let them finish.

They’ll probably never know that a developer they’ve never met once sat in front of a microphone wearing headphones too, starting a sentence, stopping halfway, picking it up again, over and over.

You spent several evenings getting that little pause just right. Somewhere, someone feels they can take their time when they talk to her.

The digital beings we each imagine might be very different. What I look forward to most is the day we put our little pieces together and see her do something none of us saw coming. Each at our own screen, we’ll break into the same smile.

**“Yeah. That’s just like her.”**
