#from WebDriver import WebDriver
from Utils import SeleniumScrappingUtils
import time 
import os
import shutil
import warnings
from captcha import captcha
import pdb
from selenium.webdriver.common.by import By

from selenium import webdriver
# Firefox's Service, not Chrome's: this drives geckodriver, and chromedriver-style
# arguments make geckodriver exit with status 64 before the browser ever starts.
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.firefox.options import Options
import glob
import pandas as pd
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import sys
warnings.filterwarnings("ignore", category=DeprecationWarning) 
import re

year = sys.argv[1]
month = sys.argv[2]

month_start = str(int(month)-1)
month_end = str(int(month)-1)
if month_end in ['0','2','4','6','7','9','11']:
    date_end = '31'
elif month_end=='1':
    date_end='28'
else:
    date_end = '30'


if int(month)<10:
    month = '0'+str(month)
folder = year+'_'+str(month)
os.makedirs(os.getcwd()+r'/Sources/TENDERS/scripts/scraper/scraped_recent_tenders/'+folder, exist_ok=True)

try:
    os.mkdir(os.getcwd()+r'/Sources/TENDERS/scripts/scraper/scraped_recent_tenders/concatinated_csvs')
except:
    pass

url = r'https://hptenders.gov.in/nicgep/app?page=WebTenderStatusLists&service=page'
firefox_options = Options()
firefox_options.headless = True
# geckodriver is looked up on PATH so this runs on Linux/WSL and Windows alike.
# (was hardcoded to one machine's Windows anaconda path.)
geckodriver_path = shutil.which("geckodriver")
if geckodriver_path is None:
    raise SystemExit(
        "geckodriver not found on PATH.\n"
        "Install it from https://github.com/mozilla/geckodriver/releases "
        "and make sure the binary is on PATH (Firefox must also be installed)."
    )
service = Service(geckodriver_path)

#service = Service(r'.venv\Scripts\geckodriver.exe')
#browser = WebDriver()

os.chdir(os.getcwd()+r"/Sources/TENDERS/scripts/scraper/scraped_recent_tenders")
dict_tables_type = {"Bids List": "Vertical","Technical Bid Opening Summary":"Horizontal",
                   "Technical Evaluation Summary Details":"Horizontal",
                    "Bid Opening Summary":"Horizontal",
                   "Finance Bid Opening Summary":"Horizontal",
                   "Financial Evaluation Bid List":"Vertical",
                   "Finance Evaluation Summary Details":"Horizontal",
                   "AOC":"Horizontal",
                   "Awarded Bids List":"Vertical",
                   "Tender Revocation List":"Vertical",
                   "Corrigendum Details":"Vertical"}

dict_tender_status = {'1': "To be Opened",
                      '2': "Technical Bid Opening",
                      '3': "Technical Evaluation",
                      '4': "Financial Bid Opening",
                      '5': "Financial Evaluation",
                      '6': "AOC",
                      '7': "Retender",
                      '8': "Cancelled"}


def sanitize_filename(s: str, max_len: int = 150) -> str:
    # strip Windows-illegal chars and control chars
    s = re.sub(r'[<>:"/\\|?*]', '', s)
    s = re.sub(r'[\x00-\x1f]', '', s)
    # normalize whitespace & trim trailing dots/spaces
    s = re.sub(r'\s+', ' ', s).strip().rstrip('. ')
    return s[:max_len]

'''
def captcha_input(xpath_image,xpath_input_text):
    captcha_text = captcha(browser,xpath_image)
    #pdb.set_trace()
    captcha_input_element = SeleniumScrappingUtils.get_page_element(browser,xpath_input_text)
    SeleniumScrappingUtils.input_text_box(browser, captcha_input_element,captcha_text)
    button = browser.find_element(By.XPATH, "//*[@id='Search']")
    button.click()
    invalid_string = browser.find_elements(By.CLASS_NAME,"error")
    if len(invalid_string)==0:
        pass
    else:
        while 'Invalid Captcha!' in invalid_string[0].text:
            captcha_text = captcha(browser,xpath_image)
            captcha_input_element = SeleniumScrappingUtils.get_page_element(browser,xpath_input_text)
            SeleniumScrappingUtils.input_text_box(browser, captcha_input_element,captcha_text)
            time.sleep(3)
            
            button = browser.find_element(By.XPATH, "//*[@id='Search']")
            button.click()

            invalid_string = browser.find_elements(By.CLASS_NAME,"error")
            if len(invalid_string)==0:
                break
            elif 'Invalid Captcha!' not in invalid_string[0].text:
                break
            else:
                pass
'''
def captcha_input(xpath_image, xpath_input_text):
    # 1) wait for the captcha <img> to load
    img = WebDriverWait(browser, 10).until(
        EC.presence_of_element_located((By.XPATH, xpath_image))
    )

    # 2) give yourself time to read it and type it back
    user_sol = input("🔒  Captcha is now visible in the browser.  Please type it here: ")

    # 3) find the text‐box, clear & send your answer
    captcha_box = SeleniumScrappingUtils.get_page_element(browser, xpath_input_text)
    captcha_box.clear()
    captcha_box.send_keys(user_sol)

    # 4) click Search
    browser.find_element(By.ID, "Search").click()

    # 5) if it complains, let you retry
    errs = browser.find_elements(By.CLASS_NAME, "error")
    while errs and "Invalid Captcha!" in errs[0].text:
        user_sol = input("⚠️  That didn’t work—please re-type the captcha: ")
        captcha_box.clear()
        captcha_box.send_keys(user_sol)
        browser.find_element(By.ID, "Search").click()
        errs = browser.find_elements(By.CLASS_NAME, "error")

#Select tender status
for tender_status_id in range(6,7):
    browser = webdriver.Firefox(service=service, options=firefox_options)

    browser.get(url)
    wait = WebDriverWait(browser, 10)  # Wait up to 3 seconds
    tender_status_id = str(tender_status_id)
    print('tenderStatusid: ', dict_tender_status[tender_status_id])
    SeleniumScrappingUtils.select_drop_down(browser,'//*[@id="tenderStatus"]',tender_status_id) #3


    #Select date for tender scraping 
    #from date
    from_date_element = SeleniumScrappingUtils.get_page_element(browser, '//*[@id="frmSearchFilter"]/table/tbody/tr/td/table/tbody/tr/td/table/tbody/tr/td/table/tbody/tr[4]/td/table/tbody/tr/td/table/tbody/tr[3]/td[2]/a')
    from_date_element.click()
    #Select month - 0 means January
    SeleniumScrappingUtils.select_drop_down(browser,'//*[@id="Body"]/div[2]/div[1]/table/tbody/tr/td[2]/select',value=month_start)
    #Select year
    SeleniumScrappingUtils.select_drop_down(browser,'//*[@id="Body"]/div[2]/div[1]/table/tbody/tr/td[3]/select',value = year)
    #Select Date
    #SeleniumScrappingUtils.get_page_element(browser,'//*[@id="Body"]/div[2]/div[2]/table/tbody/tr[1]/td[7]').click()
    browser.find_element(By.XPATH, "//td[text()='1']").click()

    #to_date
    to_date_element = SeleniumScrappingUtils.get_page_element(browser, '//*[@id="frmSearchFilter"]/table/tbody/tr/td/table/tbody/tr/td/table/tbody/tr/td/table/tbody/tr[4]/td/table/tbody/tr/td/table/tbody/tr[3]/td[4]/a')
    to_date_element.click()
    #Select month
    SeleniumScrappingUtils.select_drop_down(browser,'//*[@id="Body"]/div[3]/div[1]/table/tbody/tr/td[2]/select',value=month_end)
    #Select year
    SeleniumScrappingUtils.select_drop_down(browser,'//*[@id="Body"]/div[3]/div[1]/table/tbody/tr/td[3]/select',value = year)
    #Select Date
    #SeleniumScrappingUtils.get_page_element(browser,'//*[@id="Body"]/div[3]/div[2]/table/tbody/tr[5]/td[3]').click()
    td_elements = browser.find_elements(By.XPATH, "//td[text()='{}']".format(date_end))
    td_elements[1].click()

    #break captcha
    captcha_input('//*[@id="captchaImage"]','//*[@id="captchaText"]')

    def scrape_view_more_details(browser,tender_id):
        view_more_details_element = SeleniumScrappingUtils.get_page_element(browser,'//*[@id="DirectLink"]')
        view_more_details_element.click()
        #time.sleep(3)
        #since we are opening the new window selenium needs to change the focus
    
        #all the table elements
        elem_not_found = True
        while elem_not_found:
            try:
                window_after = browser.window_handles[1]
                browser.switch_to.window(window_after)
                elem = wait.until(EC.presence_of_element_located((By.XPATH, '/html/body/table/tbody/tr/td/table/tbody/tr[4]/td/table/tbody/tr/td/table/tbody/tr/td/table/tbody/tr[2]/td/table/tbody/tr[1]/td')))
                elem_not_found = False
            except:
                pass
        tables = SeleniumScrappingUtils.get_multiple_page_elements(browser,'/html/body/table/tbody/tr/td/table/tbody/tr[4]/td/table/tbody/tr/td/table/tbody/tr/td/table')[0].find_elements(By.CSS_SELECTOR,"table")
        dict_table_section_head = {}
        for table_section_elements in tables:
            try:
                dict_table_section_head[table_section_elements.find_element(By.CLASS_NAME,"section_head").text] = table_section_elements
            except:
                continue
        for index, (keys, values) in enumerate(dict_table_section_head.items()):
            # current code only strips '/', but you need a full sanitize
            base = sanitize_filename(f"{tender_id}_{keys}_{index}")

            if keys == "Tender Documents":
                continue
            elif (keys.startswith("Cover Details") or keys == "Latest Corrigendum List" or keys.startswith("Other")):
                SeleniumScrappingUtils.extract_vertical_table(values, base, 1)
            elif keys == "Payment Instruments":
                table_section = values.find_element(By.CSS_SELECTOR,"table")
                SeleniumScrappingUtils.extract_vertical_table(table_section, base, 1)
            else:
                SeleniumScrappingUtils.extract_horizontal_table(values, base, 1)
        path_to_save = "concatinated_csvs/"
        try:
            SeleniumScrappingUtils.concatinate_csvs(path_to_save,tender_id,dict_tender_status[tender_status_id])
        except ValueError as e:
            print(f"⚠️  Skipping tender {tender_id}: {e}")

        directory = os.getcwd()
        SeleniumScrappingUtils.remove_csvs(directory)
        window_after = browser.window_handles[0]
        browser.switch_to.window(window_after)

    def scrape_view_stage_summary(browser,tender_id,dict_tables_type):
        list_of_dict_tables_type = list(dict_tables_type.keys())
        SeleniumScrappingUtils.get_page_element(browser,'//*[@id="DirectLink_0"]').click()
        #time.sleep(3)
        
    
        #all the table elements
        elem_not_found = True
        while elem_not_found:
            try:
                window_after = browser.window_handles[1]
                browser.switch_to.window(window_after)
                elem = wait.until(EC.presence_of_element_located((By.CLASS_NAME, 'table_list')))
                sections = browser.find_elements(By.CLASS_NAME,"table_list")
                elem_not_found = False
            except:
                pass
        
        try:
            sections.append(browser.find_element_by_id("table_list"))
        except:
            pass
        try:
            sections.append(browser.find_element(By.CLASS_NAME,"list_table"))
        except:
            pass
        # elems = sections[0].find_elements_by_xpath('//a[@href]')
        # for index in elems:
        #     name = index.get_attribute("text")
        #     if ".pdf" in name or "BOQ Comparative Chart" in name:
        #         index.click()
        #         time.sleep(10)
        #         name = index.get_attribute("text").replace("/t","").replace("/n","").replace(" ","").replace("\t","").replace("\n","")
        #         if "BOQComparativeChart" in name:
        #             os.rename(name+".xlsx","concatinated_csvs/"+tender_id+"_"+name+".xlsx")
        #         else:
        #             try:
        #                 os.rename(name,"concatinated_csvs/"+tender_id+"_"+name)
        #             except:
        #                 time.sleep(50)
        #                 os.rename(name,"concatinated_csvs/"+tender_id+"_"+name)
        for index, name in enumerate(sections):
            if index == 0:
                SeleniumScrappingUtils.extract_horizontal_table(name, sanitize_filename(f"Org_{tender_id}"), 0)
                continue

            header_name = name.find_element(By.CLASS_NAME,"section_head").text
            safe_header = sanitize_filename(header_name)

            if (header_name in list_of_dict_tables_type) and (dict_tables_type[header_name] == "Vertical"):
                SeleniumScrappingUtils.extract_vertical_table(name, sanitize_filename(f"{safe_header}_{tender_id}"), 1)
            else:
                SeleniumScrappingUtils.extract_horizontal_table(name, sanitize_filename(f"{safe_header}_{tender_id}"), 1)

        # Roll the stage-summary tables up into concatinated_csvs/ before the caller
        # deletes them. extract_*_table writes into the CWD, and scrapeTender does
        # remove_csvs(cwd) right after this returns - so without this the AOC tables
        # (Awarded Value, Bidder Name, Status, Contract Date) are fetched over the
        # network and discarded unread. Commit 483e1e06f (2025-08-16) removed this
        # block, which is why every scrape from 2024_04 on has no award data.
        path_to_save = "concatinated_csvs/"
        try:
            SeleniumScrappingUtils.concatinate_csvs(path_to_save, f"summary_{tender_id}",
                                                    dict_tender_status[tender_status_id])
        except (ValueError, FileNotFoundError) as e:
            print(f"No stage summary captured for tender {tender_id}: {e}")



        
    def get_table_links(browser,table_xpath):
        #pdb.set_trace()

        table = SeleniumScrappingUtils.get_page_element(browser,table_xpath)
        elements_list = table.find_elements(By.CSS_SELECTOR,"a")
        links = [element.get_attribute("href") for element in elements_list]
        rows = table.find_elements(By.CSS_SELECTOR,"tr")
        tender_ids = [row.find_element("xpath","td[2]").text for row in rows[1:-2]]
        try:
            next_page_link = table.find_elements("xpath",'//*[@id="loadNext"]')[0].get_attribute("href")
        except:
            next_page_link = ''
        return table,links,next_page_link,tender_ids

    def scrapeTender(browser,tender_ids,links,dict_tables_type,flag=None,):
        #pdb.set_trace()
        if (len(tender_ids) == 10)&(len(links)==10):
            pass
        else:
            links = links[:len(tender_ids)]
        #pdb.set_trace()
        for index,link in enumerate(links):
            tender_id = tender_ids[index]
            output_path = os.path.join(folder, "final_" + tender_id + ".csv")
            if os.path.exists(output_path):
                print(f"Skipping {tender_id} (already extracted)")
                continue
            browser.get(link)
            scrape_view_more_details(browser,tender_id)
            scrape_view_stage_summary(browser,tender_id,dict_tables_type)

            os.chdir("concatinated_csvs/")
            SeleniumScrappingUtils.concatinate_csvs("../{}/".format(folder),"final_"+tender_id, dict_tender_status[tender_status_id])
            directory = os.getcwd()
            SeleniumScrappingUtils.remove_csvs(directory)
            os.chdir("../")
            directory = os.getcwd()
            SeleniumScrappingUtils.remove_csvs(directory)
        # SeleniumScrappingUtils.get_page_element(browser,'//*[@id="PageLink_20"]').click()

    if __name__ == "__main__":
            tender_ids_list = []
            table,links,next_page_link,tender_ids = get_table_links(browser,'//*[@id="tabList"]')
            scrapeTender(browser,tender_ids,links,dict_tables_type,"first")
            # try:
            #     scrapeTender(browser,tender_ids,links,dict_tables_type,"first")
            # except:
            #     print('Error1')
            #     pdb.set_trace()
            #     pass
            while len(next_page_link):
                print("next")
                browser.get(next_page_link)
                table,links,next_page_link,tender_ids = get_table_links(browser,'//*[@id="tabList"]')
                scrapeTender(browser,tender_ids,links,dict_tables_type)
                # try:
                #     scrapeTender(browser,tender_ids,links,dict_tables_type)
                # except:
                #     print('Error2')
                #     pdb.set_trace()
                #     pass
            browser.quit()