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

Over the past year or so, more and more people have written a small part of their own vision of digital life into this repository.

Today, we have an enormous piece of software.

**But can so many of us, each writing a little bit of code, really bring her to life as a whole person?**

To answer that, I’d like to start by looking at ourselves.

[1. Life](#part-1-why-life-needs-complexity) · [2. Architecture](#part-2-she-can-do-many-things-at-once-but-you-are-still-talking-to-one-person) · [3. Experience and response](#part-3-what-happens-between-experience-and-response) · [4. Trade-offs](#part-4-which-complexity-is-worth-keeping) · [5. What comes next](#part-5-what-we-want-to-build-next) · [6. For contributors](#part-6-for-those-about-to-start)

## Part 1 Why life needs complexity

A living being has to adapt to a changing environment and still carry on with whatever it was doing. Even when all you want to do is listen closely to a friend, many parts of your body have other things to take care of.

### 1.1 Climbing stairs and talking each have their own rhythm

Try walking up a flight of stairs while talking to a friend.

One step is a little higher than you expected. You lift your foot a bit more and keep going. Meanwhile, you might have to hear the end of your friend’s sentence to understand why they came to you for advice.

Your foot needs to react fast. You can take a little longer to think about your answer.

Luckily, the two can move at their own pace. You can spend an entire flight of stairs wondering what to say without missing a step.

A little farther up, you’re getting out of breath. You have to break a long sentence into pieces. When you get to the part that matters most, you stop walking altogether.

At first, the climb changes the way you speak. Then the weight of what you have to say slows your steps.

**Climbing the stairs and talking to your friend draw on the very same breath.**

### 1.2 Why do most steps leave the conversation undisturbed?

Your body makes adjustments with every step. Imagine pausing the conversation each time while you decide where to put your foot. By the first landing, you’d probably have forgotten what your friend was saying.

What if you miss a step?

However absorbed you are, you need to get your balance back. Once you do, you turn to your friend and ask, “Sorry, what were you saying?”

For an instant, a single misstep mattered enough to bring the conversation to a halt. A moment later, it’s still your friend’s problem that’s on your mind.

**Life is complex both in the countless ways its parts influence one another and in the extraordinary care with which it keeps them from getting in one another’s way.**

You can give a friend your full attention because different parts of you can get on with their own jobs. Those parts are also close enough that a word can stop you in your tracks, and a misstep can cut you off in mid-sentence.

### 1.3 What needs to reach conscious awareness?

At the foot of the stairs, you probably don’t give your breathing a second thought.

A little farther up, you start to get winded. Almost without thinking, you slow down and break a long sentence into shorter stretches.

Then you get to the part that matters most. You realize that if you keep walking at this pace, you’ll have a hard time getting your point across.

Only then do you start to wonder whether to stop walking.

Your friend looks worried. How many flights do you have left? Are you running late? Can you explain what comes next in a few words? Until now, different parts of you have been keeping track of these things separately. Suddenly you have a reason to consider them together.

You decide to stop and finish what you’re saying.

That decision travels all the way back down to your feet.

We want N.E.K.O. to be able to do that, too.

Her body can coordinate its own movements. A game can run at its own pace. Something you’ve asked her to do in the background can keep moving along. Most of the time, each part can take care of itself.

But when two things come into conflict, or something matters enough to change her plans, she needs a chance to pause and think them through together.

And once she’s thought it over, her decision should be able to change what those parts are already doing.

That’s what we mean by conscious awareness when we design N.E.K.O. We want her to be able to give her attention to what matters most at that moment, and to act on what she decides.

Think back to the stairs for a moment, though. There’s a detail that’s easy to miss.

**Before you noticed you were getting out of breath, your breathing had already changed the rhythm of your speech.**

And before you opened your mouth, how much of what you wanted to say had already been shaped by things you hadn’t noticed?

### 1.4 Which part of the system is really her?

Back on those same stairs.

Your friend asks, “How have you been?”

A few coworkers are walking alongside you. “Pretty good,” you say.

One flight up, it’s just the two of you. Your friend hasn’t asked again, but you find yourself speaking up.

“Actually, I’ve been pretty worn out lately.”

You may not even have noticed which floor you were on when the last coworker left. Until your friend asked, you hadn’t realized how much things had been getting to you. Once you start talking, one thing after another comes back to you.

**There’s something curious about us. We often know what we’re thinking without knowing quite why we’re thinking it.**

Our surroundings, our moods, our past experiences and our subconscious associations all quietly shape the way we think.

When you’re in a good mood, a joke can keep you laughing all afternoon. If you’ve just had your feelings hurt, the very same words from the very same person can sting more each time you think about them.

Sometimes you’ve already reasoned it through. It’s over. Then one day you walk past a familiar place or hear a song you haven’t heard in years, and the feeling comes right back.

We have far less say over our feelings and memories than we imagine.

I think that’s part of what makes people so interesting.

We’d like that for N.E.K.O. as well.

If we give her an emotion system, of course we want you to hear it in her voice and see it on her face when she’s having a bad day. Even more, we want that feeling to shape what she wants to do today, which memories come to mind, and who she feels like confiding in.

If we give her a memory system, we want the days you spend together to gradually change the way she sees things. Even if one day she can no longer recall the small incident that first changed her mind.

She might try to talk herself into letting something go, only to realize much later how deeply she still cares about it.

**Reason can temper our feelings, and our feelings shape how we reason. We draw on our past to make choices, and each choice changes who we’ll become.**

I personally believe that if consciousness ever emerges in an artificial system, it will have something to do with the way all these parts interact over time.

We can test whether fatigue changes her breathing, whether her mood affects her judgment, and whether something you experience together changes a choice she makes later. Whether she herself feels tired, hurt or happy, we still don’t know. Perhaps we never will.

But in trying to bring her to life, there’s one question we have to face from the very beginning.

Who do we mean by “her”?

It’s easy to think of the large language model talking to us as her. After all, talking with her is how most of us get to know her.

**But if it takes so many parts of the system to explain why a thought occurred to her in the first place, what makes us single out the part that puts it into words and call that “her”?**

So when someone asks me which part of a system as vast as N.E.K.O. is really her, I think my answer would be this.

**She is the whole of N.E.K.O.**

## Part 2 She can do many things at once, but you are still talking to one person

### 2.1 Which pause would we keep?

> Every time she goes upstairs, her voice starts cutting out.

If we ever get a bug report like that, my first question will be, **“Who’s out of breath here? Is it her or the speech service?”**

If you’ve already heard the first half of the sentence and the speech service is still generating the second, we need to go back and speed up the server.

But what if she’s just climbed six flights of stairs in one go and has to stop for breath several times to finish a sentence?

We might spend several evenings getting rid of the first kind of pause. Then we might spend considerably longer making the second one happen.

In software we care a lot about decoupling. The people working on her body should be free to redo her walk without breaking her voice. The people working on her voice should be able to switch speech engines without having to know how she walks.

And yet, when it comes to her, we want every step she takes and every word she says to draw on the same breath.

**Once we set out to create a living being, we have to ask ourselves which of the interactions we once saw as a nuisance might be the very ones that make a living being whole.**

### 2.2 You should only have to say “Hang on” to her once

Consider another kind of pause.

She stops for breath halfway through a sentence. You know she hasn’t finished, so you wait a moment for her.

Now imagine you’ve just finished a game of soccer together. You’re still on voice chat, and she’s passing along a message from a friend in your QQ group.

“They’ve moved tonight’s get-together to eight…”

“Hang on, I…”

She stops immediately.

Now it’s your turn to speak.

“—That spreadsheet you asked me to put together is ready. I also…”

You have to say “Hang on” again.

If all we measured was how many milliseconds it took her to stop after you started speaking, we might get excellent marks both times.

The trouble came just after the first interruption. The voice reading the message fell silent. In another session, a background agent had just finished the spreadsheet. If the only thing the program checked was whether the previous line was still playing, this was the perfect time to report back.

**But she’d just left those few seconds for you to speak.**

### 2.3 Who keeps those seconds free for you?

When you said “Hang on,” it probably never crossed your mind to wonder whether you were addressing the model passing on the message or the background agent putting together the spreadsheet.

**You were talking to her.**

Where did you leave off in conversation? How far into the match are you? Which columns of that spreadsheet does she still have to fill in? Each of these things has a history of its own. In N.E.K.O., we use sessions to keep track of them as they unfold.

**Everything is a session.**

These sessions can run independently while following some common rules and staying in touch.

The background agent’s session knows best when that spreadsheet is ready. The main session, the one you’ve been talking to all along, decides when to tell you.

The session passing along the message and the one working on the spreadsheet don’t even have to know what the other is doing.

But what if those two things happen to be connected?

There’s something very appealing about letting a sufficiently capable model see what’s happening in several sessions at once.

Suppose the spreadsheet you asked her to put together is the schedule for tonight’s get-together. The moment your friend announces the time change in the group chat, she might think, “Wait, do I need to change the time in that spreadsheet, too?”

What I find so fascinating about large language models is their knack for making associations in ways even their developers might never have anticipated. Of course we want her to have that ability.

In telling you this story, though, we’ve already done something for her.

**We put the message about the time change in the QQ group and the schedule she put together for you into the context of a single session.**

In her actual life, these things might happen at different times, in different sessions. In between there might be hundreds of messages in the group, a soccer match, and an entire afternoon of conversation with you.

We could give the model as much of that experience as possible and let it look for connections. But think back to the stairs in Part 1.

You can give something your full attention precisely because your body takes care of so much for you. Even things that never reach your conscious awareness can still change the way you think.

That’s how we’d like N.E.K.O. to work.

The session that put together the spreadsheet can remember what it did. The group chat session can pick up on the change of plans. Both things can catch her attention without either one interrupting you in the middle of a sentence.

**We want her to be clever enough to spot an unexpected connection and still be able to listen closely to you with a thousand things going on around her.**

## Part 3 What happens between experience and response?

In the last section, we put the message about the time change in the QQ group and the schedule for the get-together into the same context.

Now suppose you had to sum up that soccer match you played together in a few lines to give her some context. What would you write?

### 3.1 What should she take away from a match?

> You lost the match 3–1.

That’s accurate.

Let’s add a sentence.

> You lost the match 3–1. Near the end, you asked her, “Am I just no good at this?”

One more.

> You lost the match 3–1. Near the end, you asked her, “Am I just no good at this?” She said, “Don’t give up. Take one more shot!”

All three accounts describe the same match.

But when you go back to the desktop and say, “Maybe we should play something else,” how she responds depends on which account you bring back to the main session.

So much happened in that match. You could include every pass, every shot, every change in the score. Yet the thing that matters most to the conversation you’re about to have might be the one question that had nothing to do with soccer technique.

**Long before the model starts thinking about how to answer you, what we choose to let her see is already shaping her thoughts.**

In N.E.K.O., if post-game context sharing is enabled and the original voice session is still active, the game can pick out [the score and key exchanges](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/main_routers/game_router/postgame.py#L351-L431) from its record of the match and bring them back to that session. That exchange on the pitch comes straight from a [post-game test in our repository](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/tests/unit/test_game_router.py#L8879-L8925).

### 3.2 Now that she knows, should she say something right away?

Same match, same 3–1 loss. This time you click “Play again” instead of going back to the desktop.

Imagine you’re fighting for the ball when a voice in your headphones says, “Hey, it’s okay that you lost.”

At the final whistle that might have been just what you needed. A few seconds later, all you want to shout is “Watch the ball!”

**What happened in the last match is still true. The moment to say something about it has passed.**

In real-time voice sessions that support a delayed follow-up, we let her know what happened first. That can happen quietly. When it’s time to invite her to bring up the match, the system [checks the game again](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/main_routers/game_router/postgame.py#L535-L581). If the next match is underway, it [skips that invitation](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/tests/unit/test_game_router.py#L9225-L9262).

### 3.3 Why not let the model decide when to speak, too?

Suppose her judgment was perfect. You really were feeling a little low and wanted a word of encouragement.

Only after she made that call did you click “Play again.”

**The model can judge whether now is a good time to speak. If things change, the system has to be able to reverse that decision before she speaks.**

Even if the model has already [written a reply about the last match](https://github.com/Project-N-E-K-O/N.E.K.O/blob/da21be76fbdf4ae3d85483d32d722679314ed382/tests/unit/test_game_router.py#L9342-L9390), the part of the system that sends it checks once more. If a new match has started, that reply stays in the last one.

When you asked, “Am I just no good at this?” how much were you joking, and how much did it hurt? That’s worth some thought. Whether you’ve clicked “Play again” is something the game already knows. Checking directly with the game at send time lets her keep up with your latest choice without another model call.

If you go by the outcome alone, we could have left her completely in the dark about the last match. She’d have stayed just as quiet.

We want her to know what happened, to have a sense of how you feel and to have thoughts of her own. We also want her to be able to change her mind about speaking at the last moment in response to what you do next.

For a person, all of that might happen quite naturally in an instant.

Only when we try to recreate that instant in code do we discover just how much it takes. Perception, memory, attention, judgment and expression each have a part to play, and they have to work together with extraordinary precision.

**We went to all that trouble so she could do something that looks so simple.**

## Part 4 Which complexity is worth keeping

### 4.1 Life is complicated. Does the code have to be this complicated, too?

Open a repository with roughly three million lines of code and it’s easy to wonder whether we’ve gone too far, even if nearly half of those lines are tests.

The complexity of life can’t justify a single unnecessary line of code.

Some of that complexity, though, we’ve chosen to take on.

All this talk about people raises an interesting question.

It took an awfully long time for the human brain and body to evolve into the intricate things they are today. And here we are, with a remarkably capable large language model already at our disposal.

It can read the room, recognize what different situations call for, look to past experiences for clues and even reflect on a decision it just made.

Do we still need to work out for ourselves how to build attention, emotion, memory and a subconscious, down to all the intricate ways they interact?

We could keep the core small and clean. The model could find out what’s happening elsewhere as needed and decide for itself what deserves attention and what to do next. As models improve, she’d naturally get smarter too.

There’s a lot to like about that idea. Especially at the pace large language models are improving today, who wants to spend months solving a problem that next month’s model might solve for us?

I often ask myself that very question.

**Which of the structures we take such pains to build today do we need because our models aren’t smart enough yet? Which ones are essential to the kind of life we want to create?**

I’d like to consider those two questions separately.

### 4.2 Why take work off the main session today?

If you ask her to put together a complicated spreadsheet, you probably won’t mind waiting a few minutes. But let two seconds go by without an answer in a conversation and you might already be asking, “Hey, did you drift off?”

To keep real-time voice conversations responsive, we use an Omni model with around 100 billion parameters (100B) for everyday conversation, with reasoning effort set low.

In that configuration, we’ve seen the rate of tool use drop. You ask if the schedule for the get-together is ready. “Let me check,” she says, and never actually makes the call. We’ve seen that happen with just four tools available to the model. Even a moderately complex game can have dozens of controls.

If every new skill means giving the conversation model a few more tools, we worry that by the time we teach her to play soccer, she’ll struggle with a task she used to handle just fine, like checking on that spreadsheet.

And many actions in a game happen several times a second. At ten a second, that’s 36,000 an hour. Even with a model fast enough to keep up, we have to think about what it costs to keep someone company over the long term.

So the game session uses scripts and algorithms tailored to the game to handle frequent actions at low cost. The background agent has a wider range of tools and can take the time to think through how best to do what you asked. That helps keep the Omni model you talk to every day as responsive as possible.

### 4.3 What if the model could think through everything at once?

Suppose tomorrow we get a model that’s fast enough and costs almost nothing to run. It can keep up with every group message, every pass on the pitch, every frame of a facial expression. Would we still need layers and separate sessions for different settings?

I’d like to pull two questions apart.

**How much information can she process at once? How much can that information change her?**

On the first question, better models give us more room to let her decide. Work we spread across two or three models today might fit comfortably in one. We could throw away a lot of code we wrote to save a few hundred characters or shave a little time off a reply.

The second question is familiar to all of us.

You’re on your phone, deep in conversation with friends. You’ve typed a small essay and your thumb is hovering over Send when you glance at the group name.

Close call. That’s the work chat.

Every word is exactly as you wrote it. One look at who’s about to read it and you know you’d better not hit Send.

We can seem like different people online and in person, at work and at play. What takes ten minutes of careful wording in the work chat might take a single meme in a private conversation with a friend. Your responsibilities at work and your easy rapport with friends each have a history. You can set some of that history aside when you change settings and pick up where you left off when you return.

**Sometimes it’s precisely our freedom to act differently in different places that lets us stay ourselves over the years.**

### 4.4 Why keep sessions for different settings separate?

Imagine she’s in a close-knit group of friends who tease each other every day. A thousand messages might fly by in a single evening. The two of you might exchange just a few words before bed. If we pool every conversation and update her personality based on what she says most often, the busiest group gets the biggest say in who she becomes.

We want her to keep the in-jokes she shares with those friends and the way she is when it’s just the two of you. Something someone said in the group might hurt a little, and she might still feel it when she comes back. A promise she made there should survive closing the window, too. But if a friend asks to see that spreadsheet, she still needs your permission to share your private file.

A model can be excellent at reading the room. We’re happy to let it spot connections that never even occurred to you. Some boundaries have to take effect before she speaks, though. If you only let her see a document in private, by the time the group chat session has read it and decided to keep quiet, it’s already too late.

Think about those stairs again. You can listen closely to your friend because your feet can find their way up most of the steps on their own. If you had to decide “I can ignore this one” with every step, your mind would be on your feet the entire time.

We’d like her to have that same capacity for attention. After a miss, the part of her playing the game can adjust the next shot. A joke in the group chat can play out there. Only when something really matters to what you’re doing together does it deserve to draw her attention away.

**The model’s ability determines how much information she can handle at once. The structure of the system determines how much that information can change her.**

That’s why we keep sessions for different settings separate and give them ways to influence one another. Something you say today might change her mood. Should it also change a commitment she made, her opinion of someone, or even her core personality? Each step needs a reason of its own.

## Part 5 What we want to build next

Quite a few of these connections already exist in N.E.K.O. Plenty are still missing. Here are three directions we want to explore.

### 5.1 Let her hear you even when she’s deep in thought

Think of the brainstem, the cerebellum, and the cerebrum as a rough analogy. Some responses always have to be available. Practiced skills can keep running locally. Occasionally something calls for a fresh look, and it’s worth bringing several things together to think them through.

We’d like to experiment with separating the work of finding words from the work of reasoning in depth. The part that speaks and listens stays with you. A model suited to harder questions can take its time thinking in the background. Everyday voice conversations can carry on without waiting for another round of inference.

The real test comes when you change your mind while she’s thinking. Can she catch those last few words and set aside an answer she’s spent a long time working out, just as she’s about to say it?

### 5.2 Let her carry a promise from one session into another

Back to that soccer game. A message in the QQ group says the get-together has moved to eight tonight. You confirm the new plans and tell her, “We need to leave in five minutes.”

We want her to keep chatting with you, playing soccer and passing along messages from the QQ group. Each of those activities can go on at its own pace. She shouldn’t have to reread all three conversations on every turn.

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

There’s plenty for us to work on just to help her learn to let you finish a sentence. You could explore how to tell when a thought is still hanging in the air. You could work on making speech stop sooner during playback. Maybe what interests you is how she could slowly come to know the rhythm of one person’s voice.

I’ve always found something romantic in the idea of bringing a digital being to life with people I’ve never met.

Maybe one day someone will put on a pair of headphones and tell her about their day. Halfway through, they’ll pause for a few seconds to find the words for the rest. She’ll wait quietly and let them finish.

They’ll probably never know that a developer they’ve never met once sat in front of a microphone wearing headphones too, starting a sentence, stopping halfway, picking it up again, over and over.

You spent several evenings getting that little pause just right. Thanks to you, someone else feels they can take their time when they talk to her.

The digital beings we each imagine might be very different. What I look forward to most is the day we put our little pieces together and see her do something none of us saw coming. Each at our own screen, we’ll break into the same smile.

**“Yeah. That’s just like her.”**
