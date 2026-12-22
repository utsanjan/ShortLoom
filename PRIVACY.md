# Privacy Policy

Last updated: 22 December 2026

ShortLoom is an open-source tool that makes short videos and uploads them to its owner's own YouTube channel. It isn't a public service: there are no accounts to sign up for, and it doesn't collect data from viewers or from visitors to this page.

Anyone can run their own copy. In this policy, "you" means the person who runs a copy and connects their Google account to it. Each copy keeps its data in places its owner controls, and the developer has no access to other people's copies.

## What it can access

ShortLoom uses YouTube API Services. When you connect your Google account, it asks for permission to:

- **Upload videos** to your channel. It uploads only videos you have approved, and sets their thumbnails.
- **View your YouTube account.** It uses this to read your channel's name, check that the connection works, and read the public view, like and comment counts of its videos.
- **View your YouTube Analytics reports.** It reads the views, the views that lasted past the first seconds, average percentage watched, likes, shares, subscribers gained and how many viewers were still watching at each moment, for videos made with ShortLoom.
- **Manage your YouTube videos.** Google's name for this permission also covers captions, which ShortLoom doesn't touch. It uses it for two things: posting one comment, a question for viewers, under each of its videos once the video is live, and deleting a scheduled video, before it goes live, when you tap 🗑 Cancel. Sign-ins made before this permission was added don't have it, and then neither works.

It never sees your Google password, and it doesn't read your email, contacts or files.

If you also connect Instagram and Facebook, ShortLoom uses Meta's Graph API with a Page access token. It asks for permission to see your Pages, read their basic details, publish Reels and stories to your Facebook Page and to the Instagram professional account linked to it, post a comment under each of its Reels, set the thumbnail of its Facebook Reels, upload each Reel's cover to your Page as a hidden photo, which it deletes once Instagram has copied it, read the views, reach, saves, shares, likes, comments, average watch time and the share of plays swiped away in the first seconds of its Instagram Reels, and read the view, like and comment counts of its Facebook Reels. When you cancel a video, it deletes the Facebook Reel scheduled for it. It reads your Page's name and your Instagram username, to check that the connection works. It doesn't read your messages, other people's comments, your followers or your other posts.

## How the data is used

The data is used to upload your videos, send you a weekly summary, and help choose and write later videos.

## Where it is stored

- **Sign-in keys and tokens** are stored in a private `.env` file on your computer. If you use GitHub Actions, they are also stored in your repository's encrypted secrets.
- **Video IDs, links to your posts and statistics** are stored on your computer. If you use GitHub Actions, they are stored in your repository as an encrypted file.

## Who it is shared with

ShortLoom doesn't sell your data or use it for advertising. It sends some of it to the services it needs to work:

- **Google and YouTube** receive your videos, with their titles and descriptions.
- **Meta (Instagram and Facebook)** receive your videos, with their titles and captions, if you connect them.
- **Cloudflare** runs the relay that receives your Telegram messages and button taps, if you set it up. It keeps them until ShortLoom has collected them.
- **Telegram** delivers the messages your bot sends you, including the weekly summary.
- **Google Gemini and Groq**, the AI services that help write scripts, may receive the titles and lines of past videos, how well they did on YouTube, Instagram and Facebook, the average percentage watched, the share of viewers who stayed past the first seconds, the line where the most viewers left, and the headlines of past stories with how many people they reached against the channel's usual. They don't receive your sign-in keys. Google may use what is sent to Gemini's free plan to improve its products.
- **GitHub** runs the tool and stores the encrypted file, if you use GitHub Actions.

Each service handles data under its own privacy policy. For Google and YouTube, see the [Google Privacy Policy](https://policies.google.com/privacy). For Instagram and Facebook, see the [Meta Privacy Policy](https://www.facebook.com/privacy/policy/). By using ShortLoom with YouTube, you also agree to the [YouTube Terms of Service](https://www.youtube.com/t/terms).

## Removing access and deleting data

- To disconnect ShortLoom, remove it from your [Google account's connections](https://myaccount.google.com/connections). Its sign-in keys then stop working.
- To disconnect it from Instagram and Facebook, remove the app under [Business integrations](https://www.facebook.com/settings/?tab=business_tools) in your Facebook settings.
- To delete stored data, delete the `state` and `output` folders and the `.env` file. If you use GitHub Actions, also delete the `state` branch, the workflow artifacts and the repository secrets.
- Uploaded videos stay on YouTube, Instagram and Facebook until you delete them there. Messages stay in Telegram until you delete them.

## Changes and contact

Changes to this policy are published on this page, with a new date at the top. For questions, [open an issue](https://github.com/utsanjan/ShortLoom/issues). Issues are public, so don't include personal information.
