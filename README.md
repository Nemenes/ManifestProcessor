RUN techliquidators_live_logger.py FIRST
-grabs latest live page data
-runs on loop
-keeps old IDs to let it generate a history of listings

(3/30 THIS GRABS ONLY UNINSPECTED ITEMS)

RUN grab_all_id_jsons_from_api.py SECOND
-make sure the wayback_listings.txt is in the Older folder
-makes a main ID file in main directory
-roughly categorizes jsons
-old&live jsons in Older/All/_master
-its not frozen, let it run till completion

You wont need it but there is the chrome extension to scrape all wayback IDs by hand, incase theres new snapshots.

for the most part, the only wayback data we need is in the wayback_listings.txt (uninspected items)

we wont need to scrape wayback after we have the live logger just running 24/7 on something
