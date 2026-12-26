from __future__ import annotations

from .config import APP_TITLE
from .config import Image
from .config import _fatal
from .engine import Api
from .helpers import safe_name
from .store import config_dir
from .tray import Tray
from PIL import Image
import base64
import ctypes
import http.server
import json
import os
import queue
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

WEB = Path(__file__).parent / "web"


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
LOGO_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAQAAAAEACAYAAABccqhmAAAtf0lEQVR42u2deVhTV/rHz73ZIIQ97IsQUFkVFUUYqVpUrFprW9dp"
    "69ZFO3XUtr9prXbGtvO0j1vXkdq6jtpqtZ1Wa20Vl7qLgqIgiiBBFgFZEyCELPee3x/T49ymYU/wJryf55lnKpAQ7r3fdzvnvC9C"
    "AABYBYqiEEVRKDg4WBgWFibi42cUwG0CAOtA0zTCGKO1a9fO8fX1FV+4cOEeXBUA6CPipygK+fn50Xq9XrNp06Y5vPyccKsAwDrh"
    "P8YYLViwYKRIJJL6+/sr4KoAQB/K/d3c3KiioqJTLMsyZ86c2QgRAAD0odx/4cKFQxUKxWiKomhXV1cfiUQCFwcA+or3VyqVp1mW"
    "ZTDGuLq6+lZwcLAQrhAA2DECwX8X1lauXJmEMcZGo1GHMcY6na5p2LBhUrhCAGDHoT9CCA0cOFCsUqlKGYYxMAxjwL8xefJkb6gB"
    "AIAdh/8IIbRu3bq/ubq6BmGMWZqmhRhjFiGEXFxcHOEqAYAdh/4LFy4cwA39McaYRAHz588PhwgAAOww9GcYBikUCtGaNWsOYoxZ"
    "iqL+oC1nZ2cnMAAAYIdVf4lEgnbs2PGhl5dXBMuyRpqm/1DxDwwMDIArBgB2GPqvX79+imnob5oC7NmzZwlcMQCwE4TC/zr5xYsX"
    "R7Ulfq4BOHTo0D8gBQAAOxG/0WhEM2fODNq4cWM2qfh38BoRGAAAsBPxp6amynfs2HGVCN9c4c+kWCgAAwAAdiL+b7/9Nkcqlcrb"
    "qvrbAmAAAKCL4p84caJ8//7915ydnf3aqvibg2EYIxgAAEC2t9RHxP/kk0/6f/vttzdcXFwCuiJ+hBAyGo16MAAAYIPr/EajET3/"
    "/PMDvvnmm9symcynq+JHCKGWlpYmuKIAYGOHexBCaNWqVX8yXdbrLOTn169fPwWuKgDY0Bq/VCpFW7dunUeETM73d8cALF++fAhc"
    "WQCwgXwfIYSCg4OFp06d+pRs8umO+DHGmLxu7ty5YXCFAYDnnXwRQmj8+PGed+7cOdneDr+uMm3aND+4ygDAQ69P9vQLhUK0atWq"
    "PxHRW0r8DMMYxo4d6w5XGwB4WuiLjo6WHD9+fH13i33thf8ajaYmNjbWAa44APDM64vFYrR06dLB9fX1yp7m+20ZgPLy8iwfHx9Y"
    "dgcAvggfIYQSExOdz549m0YEa6mQ3zSKyMjI2MaNNgAAQA/n7D5CCHl5edEfffTREzqdrsnSXp8LMSgnTpzYAHcAAB5Snk+8L03T"
    "aN68eWFFRUWnrOX1zRmAtLS0WXAnAOAhCR8hhFJSUjxOnjz5EVec1vD65lKAGTNmBMIdAYBeEj433B8xYoTTvn37lnNFaYkKf1dI"
    "SEiQwZ0BACvn+FyPP3jwYMft27cv1Ov1Gksu7XXV+5eUlFz08PCg4A4BALJOVZ/s4EMIobi4OMcvvvjimZaWlrreyPM7yv9JL0BY"
    "BQAAK4X5CCE0ZswYt3379i3XarUNvZnnd2QA3n777VGmy48AAHTT23M9qaOjI5o9e3Zwenr6GlPxPSzhm24CGjdunIfpMiQAAF3w"
    "9uSEHiEkJES4YsWKkTdu3DjAN+FzxV9dXX0rICBAACkAAPQwtxcIBGjChAmeO3fufEmlUpVyi218Eb5p+H/48OF3+Cx+ITxqAJ9E"
    "T4TCMAxiGAYhhNCAAQPE06ZNG/L0008vGjFixAL0vyabeoqi6K625upNTp069TN3cjAAAGY8vWl+7OrqSs2cOTPo+++/f7OxsbGC"
    "G1rzzdu3Ff63traqo6OjJRD+A0AnRO/k5IRSUlI80tLSZt29e/e8aUjd25t3ehr+X7x4cYtpGgMpANBnO+tSFIUwxohl2QfhvVQq"
    "RcnJyfKJEyeOeuyxxxYNHDhwInkdy7JGMnJLIBCIbejvpRFCaN++fZ8zDIMEAsGDvxcA+rSXRwghd3d36sknn/TfuHHjzPz8/F9M"
    "w2db8vbtNQBRKBQivof/EAEAFi3gURSFGIZBGOMHXo+maRQRESFJTk4OGz9+/KQRI0ZMDwoKSiCv/a9uWCMp6NmStzeFzAs4evTo"
    "BqVSaaAoCrEsCwYA6DthPUIIyeVyOjEx0SspKSlu/Pjxz0ZGRk6USqVy0/DeHkSPfr9nQUhRFL1169btxPjxOfwHAwB0eYmOZVmE"
    "MUYY4wffl0qlaMSIEW4JCQkRo0ePnjR48OAp/v7+Q0xm4+lJjsznpbueeH+Kouhr167t+/XXX2v47v3BAAAdeneu4LmeTCaTUYMG"
    "DZINGzZMMW7cuCnR0dEpYWFhY7nvww3tKYqi7cXLd1QA3Lx58z+1Wq1NFP9gdwKI3azYTXF1daXi4uJchw4dqhg3btzUyMjIsSEh"
    "IaNMx2ITL09C4b5yHYmhKysruzx48OAktVqNfzOCEAEA/Ba76UMqEolQTEyMY2xsrP/AgQMVCQkJExQKxYjQ0NBH0B9HXj8I6/uK"
    "l2/P+3/yySevqFQqbCtLfxAB9IGcnWytNYdEIkEKhUIyaNAgn8jISEVCQkJKQEBA1MCBAyeIxWJZR4LvS16+o8r/7du3j8THx0/S"
    "aDQ24f0hArBTsZvL2Une3r9/fweFQuERFRWlSE5OntyvX78hQUFB8Y6Ojh5tiZ1buOvLHr4jVq9evai5uRnb0sYfMAB2WKBDCCE3"
    "NzcqJibGuV+/fh7Dhg0bHB8fP97f3z8qODg4QSQSSc15MYwxC+F812AYRi8QCMSHDx9+Z//+/aV8X/aDFMCGvTtZbzfFzc2NioqK"
    "kg0cONB3+PDhw/r37z9EoVAkKBSK0W2FrKZih1C+62CMWYwxq9PpGpOSkgKvXbumtbVtvxAB8NzDc4/Fkpw9IiLCMSIiwispKSk+"
    "Li5uTGho6Ajuzrr2wnh7XYN/WLm/QCAQr1+/frotih8iAJ6eg+ciFovRsGHDnGNjYwPHjh07bvDgwanh4eFjzYXx5sQOnt26hb/s"
    "7Oy9ycnJf9ZqtWZXVMAAAKi9WfTm1t2jo6Mlw4cPD0pOTk4ePnz4lNjY2KcgjOdn6D969OjgzMxMDU3TvN/1BykAT0TPMMzvHhYv"
    "Ly86Pj7ec8KECX9KSkqaGhsb+4RpVd50+Q3CePRQC39CodBhxYoVj2ZmZmrguC/QpfbVCCEUEREhfuGFFwb+/PPP71VWVl4311SC"
    "HIvlc/ebvgZp9rF3796/mutbaHPpJ0jUup6ey7Bhw6QTJ04cMn78+JnDhw//M/d0nOm+eQjn+bvkl5GRsTU1NfWlpqYmm9nwAwag"
    "lwp5pkt1Q4YMcZw0adLQyZMnz4uPj3+GW7zrq/vmkQ0X/YqLi8+MHj360bKyMsZW837ACp1vuPTr10+4ePHiqLNnz6aR+fMEg8Gg"
    "5XtTS8D8jD+VSlWamJjojBAM+YAw3yS3FwqFaPz48Z47d+58qb6+XmmuoSWI3nbFr9Ppmh5//HEfED+CCbTcfff+/v6CZcuWxWVm"
    "Zu4yV8QD0du++PV6vWbGjBmBxNADfVT43GpvdHS05F//+teMqqqqXFvqWQ90Tfytra1qED9U9B/8e/To0W5fffXVyxqNpsYWe9YD"
    "nV/qq6uruzN16lRfEH8fFT431E9NTZUfPHhwFR8HUQKWF/+dO3dODh8+3AnE38er+snJya4//fTTahC+fUPSN4wx/vXXXz/u16+f"
    "EAp+fTDPJ8TExDh8/fXXr5CHgvuAAPaZ72OM8c6dO1+SyWQUiL+P5vk+Pj70hg0bHucOpATh2y8Gg0GLMcbNzc33Fy9eHMV9JoA+"
    "Fu7PnTs3rLi4+CyE+n3D6xPPn5ub+wPZ4GNa9AX6gNePiYlx+PHHH9/megUQvv0X+jDGeMeOHc97eXnREPL3wVyfpmn06quvDlWp"
    "VKWmXgGwT69PDHtJScnFZ555JsRc/QfoAyH/gAEDxIcPH34H8vy+IXzu/d26deu8gIAAAYT8fSzkJzz99NMB5Aw+5Pl9Y2kPY4wv"
    "Xry4ZeLEiXLw+n005HdwcEAff/zxNPD6fUv4d+/ePb906dLBIpHI7CYvoA+IPywsTHTy5MmPyAMCub79C1+lUpW+//774319fWnw"
    "+n043x8zZoxbSUnJRfD6fUP4DQ0Ndz/99NOnwsPDRW0d5gL6SJvtRYsWRbW0tNSB+O2/uFdTU3P7k08+ebJ///4gfBA/QqtXrx5t"
    "brsnYPvenlu4LSsru/zee+89GhISImyrbwPQx8T/4YcfToW1ffsRvam3xxjjK1eufL1kyZJBPj4+NAgfxP/gxqelpc2CJT77C/Ex"
    "xri+vl65Z8+eJVOmTPGRSCQIhA/8rrpLlvlA/Pbj6Y1Go+7ChQubX3/99XhumA85PoAQ+l/DhpUrVyaB+G0zpzdXoM3Ly/vxgw8+"
    "mDB8+HAnrncnDVlB+DAXAAmFQmQ0GtFzzz2n2LVrVxHDMHros494P1cPY8yajjjT6/XNOTk5Pxw7duyrI0eOXMrKylK3tLT8ztvj"
    "NkakA33QAJCZbAkJCbJjx44VyGQyHzI/D24t/wT/2z0Tc7+vVqvLMjMz9x47duz79PT0nNzcXC13ohIRPbbBybtgAJB19/azLIsC"
    "AgIEp0+fPhYWFjaWTG+B28pfwbMsa8zLy/vxzJkz+zIyMjLPnz9fVlxcbDRXzzE3ORmA6cAPcj+JRIJ27ty5JiwsbCyZ2wa39OGI"
    "HWPM0jQtNJd+KZXK0+fPn9977ty5M1lZWSU3b95saW1t/cOuTSJ4mLQLBqBD788wDHr33XcfS0lJ+T+j0dgqFAod4Hb2nmcn+bup"
    "2LVabX15efmVrKysH7Ozsy+fP3/+Vk5OTnNzczM25+VJTm80GuEiQwrQ+bw/NTVVfvjw4XswXNO6QjcXxhMMBkNLRUXFtby8vGM3"
    "b97MysnJuZmZmVleVlam12g0ZjswQT4PBqBHnh9jjLy8vOiMjIxfQ0NDH4G8v3sib6si35YhValUJZWVlTeuX79+NCcnJ0upVN67"
    "efNmdVlZmU6lUuG25iqQsB4EDymARXJ/lmXRhg0bXgwNDX0E8v6uCZ0bure1WqJSqUqqqqry8vLyfi0tLS0sLy8vv3r1alFhYWFT"
    "Q0MDw12WM7cLk4idZVlYroMIwPKh/9SpU30PHjxYCeLvXI6O2ph1r1KpSsrLy7OLioqy7t27pywsLCzIyckpKS4ubq6urjZqtdp2"
    "JyZxQ3nw7mAAeqXqL5VK0aVLlw5ER0c/0ZdDf1OxtxW66/X6ZpVKVapUKi/cvHnzglKpLCgtLa3Mz8+/f//+fV1lZaXRYDB0aiai"
    "PYmd1CIAG0kBSNX/lVdeSYiOjn6iL3l/06U2gUAgpiiKNhV8c3Pz/dLS0su5ubkn7t69W5CdnZ2Xm5t7v7a21lBTU8O29cC3JXR7"
    "Dd9B/DYWAZBw08/PT3D9+vWbnp6e4fa826+jjTRE7Eql8uytW7fOFRYW3jh37tz1wsJCdUVFhYG7vt7W2DMigL4WvhPxS6VSZK6W"
    "AREAf0WBli9fPlEulw+wN+9vTvBc44YxZsvKyi5nZmb+5/r165du3LhRlJubW1NWVmbQ6XTtenSuwPv65hqyIhEfH+80efLk+Hff"
    "ffc0+RoYAJ57/9DQUOELL7zwL7LbzB5Ez7KssS3BFxUV/ZqRkfHd5cuXL54/f77w7t272vr6etwZsUPlve0akkgkQp9//nlaVlbW"
    "Ee7XAcTvM/7r1q2bbOs9/cixV9PuRAzDGPLz83/Zt2/f8ldffXVofHy8k4uLC2VO7EKh8EHjC3h4Oy9+clx8w4YNj2OM8Zw5c/pB"
    "h2AbGeTh7e1NV1RUZNtiK2/S3MK0N4FarS4/dOjQP1asWDFy5MiRMicnJ7N/P4jdcr0i/vKXv8QQJ5KQkCADA2Aj3n/JkiWDbMn7"
    "m2taiTHGFRUV2d9+++3rCxcuHKBQKEQg+N4T/9NPPx1AxoDfu3fvqqenJwUpAM/DNoqikIODA8rOzv6G796/ra42d+7cObl58+bn"
    "pk6d6uvt7U2bm1sAgrfuTIipU6f6ajSaGvL8HDly5H0Qv414//Hjx3sSgdlK08rKysrrW7ZsmZuamio3zeW5Xh6wXupIru/cuXPD"
    "Wltb1RhjrNfrNRhjvGXLlrkQ/tuIAfjqq69e5mP4b1rMYxjGcOLEiQ2LFy+O8vf3F5j+LdC/rnefG4QQeu+99x7l3h9yv5577jkF"
    "GAAbWLLx9PSk7t27d5UvEYC53L64uPjs+vXrp8THxzuB6PkR8vv4+ND79+9/lQifZVmG3LOWlpY60lUYojCeW/Hp06cH8mGij+nc"
    "OYwxPnv2bNrChQsHeHh4UKYPIYj+4QgfIYQmTJjgWVhYeNy0MzR5hjIzM3eJxWIENQAbWP7bvn37QnPie1jC12q1Dfv27Vs+btw4"
    "D1ODBd7k4Qrf29ub3rhx40widHNzBTDG+MMPP5wK4b8NhP+Ojo7o1q1bhx9GBGBuxPSnn3761KBBgxxgIAW/hC8SidDChQsHFBUV"
    "nWpvBiT52uzZs4PBANhA+D9q1CgXkr/1dnGPu1nns88+m84dMQ0DKfghfJqm0YwZMwIvX778b+69M/e8kK+1traqydRgiNiQ7Uz4"
    "6a3lPOIlGIYx/Pvf/34hMjJSAmH+w5/1yBW+RCJBc+bM6Xf+/PkvzN279oz6mTNnNhLjDQac5ynA0aNHP+gtA8D9HSdOnNgwevRo"
    "NxD+w60BmYbocrmcfvnll6OvXr26p7PCN72/q1evHg3hvw3g5ub2YPnPmvk/N8UoKyu7/MILLww0t5kE6H1PT0hISJBt3LhxZmlp"
    "aUZXhc8N/w0Gg3bo0KFSCP9tgBEjRjiZ3kBrev3t27cvDAgIEJjLNQHrCt7ctY6IiBC/9tprw86dO7eJK3RzJyk7Y+QxxvjSpUvb"
    "RSIRhP+2wLPPPhtqLe/PrfDn5+f/MmXKFB9zu8gAy57paE/wIpEIxcXFOS5fvnzIiRMnNmi12ob2dl12x9CvXLkyCe6xjZCWljbL"
    "Gvk/9yHavn37QrlcTkO4b1mvToRO+ha0leP369dPOHPmzKDPPvtselZW1m5yUs9U9D2JAMlr1Wp1OTl9CfcZ8b8jUGRkZIKl35O0"
    "Eauvry968803J2/duvU2t9U40PkCLTeMJj32GIYx21uQpmnk7e1N+/v7OyQnJw+IjY0dHBsbOzoiImKCi4tLgOk9Ih2OLdHyjWVZ"
    "o0AgEP/yyy/rlUqlAdp/2YABEAgEyMXFxcuSTT+J+LOzs/fOnz9/YU5OTitpNdbXxc/Nh7miNu2eyxW4OaFTFIUCAgIEbm5uon79"
    "+rnExsYqwsPDBw4aNGhsWFjYKDc3t36mrdxYljWS1u4URdGW7vNIft/u3bv3wtZfGzEAv3mLGEsYAG4b7Z07d764bNmybWq1GguF"
    "QrsbRNmekNtqsmo6eruj7sAymYxydnamXF1dhb6+vtKYmJhgHx8fLx8fH/9BgwaNGTBgwFgXF5eAtoRMPDxpaU4mCVvjejAMo6dp"
    "Wpibm/v9yZMnq8mocYDnBsDLy0vs7u4egiw0EoumaeEHH3wwYdWqVcdIhGGL4jcNv7niNh3B1ZU231KpFDk4OFAikYgSi8WUi4uL"
    "0M/Pzyk0NNQ7MDDQz8PDQ+7u7i4PCgqKDAgIiHFxcfGTyWTejo6OHp1peMqdX9DbnZwpiqK3bt36nlarhVTPVgyAXC53FIvFsp5E"
    "ACSsZFnW+Ne//jUuLS0tlxR/bOEh4Iqcm2N3JG43NzfKwcGBkkgktIODA+3h4SHx8/Nzdnd3l7m5ublIpVJHZ2dnF1dXV3dXV1dP"
    "Hx+fkICAgGhnZ2cfoVDoIBAIRI6Oju4ODg5unfWyZKgoV+jWCOe7c/9LSkou7N69O4fMkwRswAB4eno60TQtJA9Wd2++Vqutnz9/"
    "ftz+/fvLBALBH8JdPoqdm2ubflaBQIA8PDxod3d3YWhoqEtYWJivTCZzcnV1dQkJCRkQEhIS6+/vHy2TybwlEomzWCx2EovFsu5c"
    "Q64H594HPom8M97/888/f62hoQGD97chA+Dq6upk+uB1VfzNzc33//znPw8+dOjQfb7l+9x1cRK6m4rd1dWVCggIECckJASHh4eH"
    "BAUFKaKjox/x9/ePcXV1DWwv/DZ3TUg61JZQTK8z38Xd0d9LURStVCpPf/nll5fB+9teDcCjJ2Ffa2uravbs2YMOHz5czRfxc5t+"
    "Eg9PHkpXV1cqODhYMmLEiODY2NjouLi4MWFhYYlyubx/W6E48dDcKcBtibmvDU8lg2PWr1//F7VaDd7f1gyAr6+vX3cLfgzD6OfN"
    "m8cL8RPRmxbonJ2dqcjISGlSUtKAxMTE0YmJibP9/f2HmPO4ZJmMbzk2n70/We7duXPnTfD+NmgAPDw8vLt745cuXRq3f//+socl"
    "/rZEHxQUJEhJSQkdM2bMmOTk5GdDQkL+ZOqZyRJZby2T2fNA1TfeeGOJVqtFsPHHBjlw4MBbXTkHQLYLb9iw4XFuPwHUy5uXTLe9"
    "hoWFiZYvXz4kPT19TV1d3R1zn9sS212B/0K2En/xxRfPwJ5/G+bnn39+r7MGgIh/z549S3q7RZe5BqBBQUGCl156KTI9PX2NRqOp"
    "AcH33mwGjDEuKChId3d3p+DEnw1z5MiR9ztjAMj3b9y4ccDNza3Xbrq548LJycmumzdvfq6+vl5pTvQgeOv2b2QYxtDa2qp+5JFH"
    "XMH79wEDQG56U1NT1ZAhQxx766Zzf4dAIEBPPfWU/8mTJz8C0T/80B+O+9oJP/300+qODAAJ/ZcvXz6kN/J+7nFhoVCIZs2aFXzx"
    "4sUtpp8JRP9wxL9r165FMJPBTuBOdGkv9D98+PA71r7ppuH+lClTfLjCb2sKMNB73ZsvXLiw2cnJCTr92Avbtm1b0JYBIKG/SqUq"
    "tXaDB67wo6OjJd99993/dacnHWA98RcWFh6HMV92xtq1aye1ZQDIjX/ttdeGWSvf43p9Jycn9M4774xRq9XlXAMEEnz44i8tLc2I"
    "jo6WQN5vZyxbtizOnAEg/75y5crXYrH4d9trLT2SjFT2s7KydptrIgo83Jy/tLQ0IzY21gHEb4fMnj072Fw3YBJ2p6amyq1x48n7"
    "0TSNVq5cmURmyUOOzy/x3759+yh4fjvmscce82or7Dt+/Ph6a+R75EHy8/OjyUYkPkwlBn7fxfncuXObgoODhSB+O2bkyJEy4n1N"
    "RzuTFt6WvPnkvZKSkpzz8/N/Aa/Pvx1+GGO8bdu2Bc7OzhSI386JioqSNDc33zctumVlZe229GAH8iDNmDEjkGzdhVyfX16/tbVV"
    "vWLFipHm6jSAHeLl5UWXlJRcNH0QXnzxxQhLWn/yPi+99FIkyS9B/Pzw+iT6ys/P/+XRRx91N+2pACD7Hg9ORj4TYVZWVl738vKi"
    "LdXamYh/yZIlgyDf55/XxxjjtLS0WZ6enhDy90WOHz++HmOMdTpdE8YYb9y4caalHgSybXj+/Pnhph4HePjCz87O/mbSpEleMK6t"
    "D7N3796/csdDJSUlOVtiaCd5/ZQpU3z0er0GdvTxR/hVVVW5f/vb30Y4OTkhCPn7OG+//fYo8mBcuXLla+K1e/JAkOLRoEGDHGpr"
    "awsg7H94OT5X+Gq1uvyzzz6bTrb0gtdHMBtQqVSWk/8+evToTqPRiHrS5osYDg8PD+qbb775ztPTsz8ZFwa3H/VKuy7S25C0OKup"
    "qcnfs2fPyk2bNh2+ffu2ngifZVlo4tnXGTt2rDtJAUaNGuXSE6/ATR3IQSOo9vdeiG96rQsKCtL//ve/J5MNPTCdGfgDMTExDhhj"
    "XFZWdlkmk1E9Cf+J+J955pkQEP/DEX1zc/P9n3/++b1Zs2YFu7q6Utx7A8IHkJnhIFRjY2PFsWPH1vZE/KSQFBAQIKioqMhmWZaB"
    "ir/l23GZ2zmp1Wobzp49m/b666/HR0ZGSkyNMggfagBtolarsVqtLs/Pz88iQu5uXogxRmvWrHnRz88vDvL+ng1aJW23SetyMtab"
    "/FxVVVXOpUuXvjl//vyJ9PT03OvXr2u5qRhp0w05PhiAdnN2jDHKy8s7duXKlWzUgyU/hmHQqFGjXObMmfMpmRwEt7tzvfVNrqXY"
    "3LDW+vr6otu3b5+8ePHiT8ePH7947dq1usrKStPXPpiEBMIHA9BpA7Bu3boNd+/ebUaoe3PdMcaIoij09ttvvykQCMRkXrw9eubO"
    "fs/c10zHirU1j1GtVpdVVFTkFBcXZ2VkZJy4du1aQU5OTl1JSYnRXNoForcdKHvcTswwDBo3bpxHenp6Df5tXpwthNidEWpPRqe3"
    "h0ajqa6urs4vLy/Pra6uvltcXJx/69atgtLS0tqioqLGiooKo06na7PQytcJzICN1QC4hb/uPFDkNcuWLVtCURRNRl3zLbw2N/Ov"
    "O+9tNBpbjUZjq8Fg0DIMo9fpdE06na5Zr9dr9Hp9i16vb9FoNA06nU7T0tLS2NjYWFdbW1tZWlpaWllZWdvU1KRtbm7WV1RUaCor"
    "Kw2NjY24vftCCnjg5SEC4K33j4+Pd7p48WKtQCAQW8Nboi6M5eZugDGHTqdrrK+vV9bV1d3VarVqjUbTUFtbW37v3j1lfX19nUql"
    "Ujc2NmpUKpVGo9Ho9Xo9YzQaWYZhWKPRiA0GA6vX61mDwcAajUas0+nY1tZWbDAYkMFgwEajscsiNd2KizF+8D8AIgA+58UIIYSe"
    "f/75qUKh0KG3Kv9ktxspmpkKXqPRVCuVynNVVVWFVVVVxTk5OVcrKipqamtrmyoqKjTV1dX6hoYG1mAwWD2qaqunAlfkMFQTIgDb"
    "+0N+Kz65u7tTubm5mQEBAcOsWf0nXt6chy8rK7tUWFh47uTJkz/k5eUp8/Pz65RKpV6v13fq7+hs4xNzHrktLw3eG7DrCIDsFxgz"
    "ZoyftcRv6unJ16urq29mZ2cfSE9P//7KlStFOTk56oaGBtxeDm3qedv6NwAAXTjx9/XXX79ietzU0sdXyVbl7du3L5w+fXqgt7c3"
    "3dY5BLLzDY63AoCV81sPDw/q3r17V821FreE8FtbW9UHDx5cNW/evDDSpcic4EHsAIB6t/qPEEKTJk3yspT4ucKvra0t+PTTT58a"
    "PHiwo+nvBcEDAE8MwD//+c+Unp7647YJq6uru7N27dpJ3IYVNE1bVPQw2BIALJQCkMEe3TUA3Ndt27ZtQXh4uMgSp9hI8U8gECCh"
    "UAh1AQCwtPjd3d2p8vLyrO60++IeFb5+/fq3EydOlPdE+F2tB0ilUiQWw0FFAMEyYHfX/xUKhaO/v/+Q38J0YVfW88nPf/zxx9Pe"
    "fffdH9VqNSYn2Tq7i467xMcwzO9eJ5VKUUREhDQ6OtrXx8fHUy6XyxUKRYSHh4e/VCp1dXR0dFmwYMGCa9euacmxWQAAupD/T5s2"
    "za+r3p+E/LW1tQWzZ88O7k5jSnMdi52cnFBycrLrW2+9lXjs2LG1SqXydHtpySuvvBJrbo8AAACd7PX/xhtvJHQl/yc/d/Xq1T3c"
    "cdOdzctJTk8QiURowoQJnl988cUzhYWFx9v6nUajUWcwGLRk7sGqVav+BGOvAKCHEcCXX375bGcNAJk6dPr06c/kcjnNNSRd9fiB"
    "gYGCN998c+SVK1e+bkvwpgNISJRy5syZjeT9oCAIAKj7OwB/+umn1Z0xAOT7J06c2ODi4tKl8VNcL61QKEQff/zxtPv37+eZbhzq"
    "aOIQ6adHZt9BL3wAQD074XbhwoXNHdUAiPgvXbq03c3NrUviJz/n6OiI3nrrrcS6uro73PftbO2BfIYjR468D6E/AFjAADg5OaGC"
    "goL09gwA8ciVlZXXycaezoifW5xLTEx0zsjI2MYVc1d3HZLPN2PGjEDw/gBgAQPg5+dH19TU3G5rGzC3Z/0TTzzh2xXxE5YsWTJI"
    "o9HUdFf4XPFXVFRkk+m3kPsDQA/z/7CwMFFLS0tdWwaAhN3vv//+eIQ6V/Aj7y2RSNCOHTueN7dbsLs7Dffv3/8qhP8AYCEDEBkZ"
    "KdHr9RpzBoB43czMzF0SiaRTW3DJ+zo6OqIDBw681ROvb84APP/88wMsMfEYAMAAoP+OEyNLe1yRcqfXJCcnu3Ym9Cc5v0QieSB+"
    "8t49PVpM/j8+Pt4JIgAAsJABiI2NdSDelWsAyNe2b9++sLPiNx0magnxcz9XVVVVro+PDw0GAACsGAGQAz4NDQ13Q0NDhZ3ZakvE"
    "v3Tp0sGWFL/pEiR3+RIAHqqG7OGPYFkWmw7UIDPpd+3a9VpxcbGxo0M2pKfgyJEjZevWrTvDsqzRGh2FKysrCzHGiKZp6P0HgAGw"
    "BEajEXMHgGCMWYFAIG5qaqrcuHHjIXJisKPlPqlUijZu3LhJIpG4WGsCz40bNzLB+wNgACyITqdj9Xq9huv9EULo6NGjHxYWFhoo"
    "iurQ+7MsixYtWjR02LBhz1pzlmBhYWExPHYAgCy3EUgul9OkGSh3H/7EiRPlHS23kZZc3t7edGVl5XWycoAtDPczwQ5AACIAC6JS"
    "qdiampo73Ny/sLDw2JkzZ2o7mnRDcvGXX3452dfXd5C1homQdEKlUrXCYweAAUCWGQVGURQyGo2otra2hBv+f/fddxtaWloezKhv"
    "y/szDIM8PT2pF1988UMy6cdaE4B1Ol1jY2OjASb1AGAALJwGqNXqaoQQEgqFDizLGg8cOHC+szv+pk+fHmntUWK/ef/S+vp6MAAA"
    "GABLG4Dy8vIi0g9QqVSezsvL03QU/rMsiyiKQtOnT59nuoxojQhArVZXNDY2QsM/AAyApQ1AZWVlBfnaxYsXv9VoNO2G/yT3j4qK"
    "kiQnJy/uaIy3JWhpaWnozIBQAAAD0MWR4KWlpVXka9nZ2R2utZPwf/z48VESicSFYRi9NfJ/bgTQ1NRUazQa4akDwABYmtLS0npS"
    "BMzIyCjsKM8mbbtTUlIe763PqNVqG7mtzAEADICFIoCGhgYdQgjV1NTkFxQUNJMcv71ZAp6entTQoUOnWWvXH/rjhqUW2AUIgAGw"
    "ggEoLy/XNzQ0FFdUVOQ2NDTgzlT/FQqF1M/Pb3BvGYCmpqYGMAAAGAAroFarcV1dnbKkpCSHZdlOHbaJiorypSiKJpuHrL0K0NTU"
    "pIJHDgADYOEIgHj00tLSa/fu3VN21ssOHz58GFeg1qa1tbUFHjkAwWxAZJWlwOPHj/+nrq5O1dm0ITAwMKyXPh+NEELNzc1N8MgB"
    "YACsVAc4evTodaPRyHa0AkCKg+7u7n69+Tlra2vr4JEDwAAgizcEQQghlJ2d3UKE39EKgEwmo4KCgnqlAEjev66uTg2PHAA1ACtH"
    "Ap3B2dmZcnFx8eutFQCEEGpqatLCIweAAeBBvUAikdAikUjayzUAHTxyABgAHiASiSihUCjphaiEpSiKZhhGr1KpdHASEAADwAOc"
    "nJyEYrFY1lu/r6mpqfL+/fvQDAQAA8CHFMDFxUUsFAodrF0DIHsM6urqlA0NDSxEAAAYAB7g7OwsQeh/HYSsbQBKSkquNjc3YzgI"
    "BIAB4AFSqVTcm7+vsrKyCKYBAWAAeIKDg4O4N7cBFxYW3oTHDQADwBNkMpljby4BXrt27TY8bgAYAJ7g5eXliXphCZCmaaHBYGgp"
    "LCxsgAIgAAaAJ3h7e/taOwUg711eXp5VUVGhBwMAgAHgTw3AsTciAIQQun379hmVSgUrAAAYAMSfnYCS3joHcOPGjUuwAgCAAUD8"
    "OTDk4OBg9XMApM34yZMnL8GjBoAB4JEB8PLyCu6NMwBNTU2Vt27dggIgAAYA8WAbMMYYOTg4oICAgGhrpgBkh+G5c+e2lpSUGCH/"
    "B8AA8GecuMDT0zO0N2oAp06dOkz6FoIBAMAA8AC5XC52c3PrZ83wXyAQiBmG0Z86deoGhP8AGAAeRQAymUwkEAjE1ooAOMt/R2/c"
    "uKEBAwCAAeARgYGBbtY8CUgMwOHDh79saWlpd0gpAIAB6OUIICIiQmEtA0C2/xqNxtbvvvvuFHh/AAwA4tcSoL+/f5C1wn8yZSgn"
    "J+f77OxsCP8BMACIR+3DaZpGUVFRSdYyAOQ99+7d+4nBYIDwHwB4Yen+NxBU1NjYWIExxizLMtiCkPdTqVSlwcHBQtj+C0AEwLP8"
    "PygoyMnZ2dmP7NSzxuafAwcOvFdaWmqkabrNASUAAAbgITB06FCrFQBJ8W/Lli37YQw4AAYA8a8AmJiYONoa788wjJ6iKPro0aNr"
    "zp8/30hRFGIYBp4wAOBL+O/o6Ihu3rz5E8YYMwxjsGT+T95v3LhxHgghJBAI4MIDAJ8KgNHR0RK9Xq+xdAHQaDTqMMb42LFja2ma"
    "hsIfAPAJ4o0XLVoUZWnvz7IswzCMQa/Xa0aOHCmDyj8ANQCe5v8pKSmplu4DyLKskaZp4e7du5dkZGQ0Q+UfAHia/+fl5f1oyQiA"
    "YRgDy7JMbW1tQUhIiJCiKPD+AMDH/D8hIUFGBGvp3P+NN95IgMIfAPA4/3/zzTdHckVrKfFfunRpu1QqRTRNw7o/APA1BUhPT19j"
    "KQNACn8tLS11I0aMcILCHwDwOPwPCwsTNTU1VVlq+c9gMGgxxvj111+Ph9AfAHge/i9YsKC/pYp/JIL44YcfVtA0jQQCAYT+AMDn"
    "8P/QoUP/YFmW6Wn4TwzInTt3Tvr6+tIQ+gMAz8P/0NBQoSXCf7KC0NTUVJWYmOgM4gcAGwj/V6xY0ePqP4kejEajbubMmUGQ9wOA"
    "DYT/IpEIZWdnf9PT/J8U/ch6v1AohAsMAHz2/hRFodTUVDlZsuuu5yfi37Bhw+Pc9wYAgOf5/759+5Z3N/znFg03bdo0h7wviB8A"
    "eC5+iqJQTEyMQ3Nz832WZZmuFv+44v/8889ng/gBwMa8/9atW+d1x/tzzwuQsJ+iKBA/ANiK94+MjJR0x/uTWgHLsgwp+IHnBwAb"
    "8/67d+9e3FXvT362vr5eOWPGjEAQPwAg21v3Hzp0qFSr1TZ09ugvt9Kfn5//y/Dhw51gnR8AbDT8P3jw4KrOen/u8uDBgwdXke29"
    "sM4PADbo/Z988kn/zm76IQbCYDBoV69ePZq8B3h+ALAxz0/TNHJzc6MKCgrSOzIA3NQgPz//l9TUVLlpDQEAABvz/h999NET7Ynf"
    "9DTgli1b5srlchp29wGAjYs/JSXFw2AwaNsq/HGFX1hYeHzatGl+pu8BAIANLvkFBQUJiouLz5rz/kajUUcMQktLS926desmE68P"
    "S3wAgGz3pB9N00gikaDjx4+vN/XyDMMYuMbghx9+WBEXF+cIXh8A7ED8RMCbNm2awxW/qfBPnz79GbfIB7k+ANiJ+N96661EsozH"
    "DfUxxvjs2bNps2bNCiY/CwM7AMBOwn6EEHrjjTcSMMZYp9M1cYV/7ty5TTNnzgzibuSBcB8AkH0U/BBC6IMPPphgWuVPT09fM23a"
    "ND/uz0G4DwDIfpb6hEIh+vLLL58lom9oaLi7e/fuxWPHjnU31w0IAAA7ITw8XHT58uV/Y4xxTk7Of1auXJkUHh4uMq0NgPABwI5y"
    "fqFQiGbMmBF44cKFzf/5z3/+NmHCBE+JRPK71AByfACw04EeQ4YMcVy8eHFU//79RaZhPlT1AaDn/D+gdkQGhO75hAAAAABJRU5E"
    "rkJggg=="
)


def make_icon(dest: str) -> None:
    """Write an .ico from the built-in logo (used by build.bat for the exe icon)."""
    if Image is None:
        raise SystemExit("Pillow is needed to make the icon.")
    import io
    img = Image.open(io.BytesIO(base64.b64decode(LOGO_PNG))).convert("RGBA")
    img.save(dest, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


# The window design (what used to be ui.html).


def _enable_dpi_awareness() -> None:
    """Crisp dialogs on high-DPI Windows screens, and our own taskbar identity."""
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Flowlogoless.Downloader")
        except Exception:  # noqa: BLE001
            pass
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


def _paint_title_bar(window) -> None:
    """Give the Windows title bar the app's background colour (Windows 11; Windows 10 gets the dark bar)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = wintypes.HWND(window.native.Handle.ToInt64())
        set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        # 20: dark mode, 35: title bar colour, 34: border colour (colours are written 0x00BBGGRR)
        for attr, value in ((20, 1), (35, 0x000E0907), (34, 0x000E0907), (36, 0x00F8F4F2)):
            v = ctypes.c_int(value)
            set_attr(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:  # noqa: BLE001
        pass


def _let_windows_close(window) -> None:
    """Shutting down, signing out or an installer must really close the app, not just hide it."""
    if os.name != "nt":
        return
    try:
        def closing(_sender, args):
            if int(args.CloseReason) != 3:  # 3 = the person (or the app itself) closed it
                args.Cancel = False
        window.native.FormClosing += closing
    except Exception:  # noqa: BLE001
        pass


def _already_running() -> bool:
    """If a copy is already open (maybe only in the tray), bring up its window instead."""
    try:
        port, token = (config_dir() / "running").read_text("utf-8").split()
        req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/show_window", data=b"[]", headers={"X-Token": token})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
        with opener.open(req, timeout=2) as r:
            return r.read() == b"true"
    except Exception:  # noqa: BLE001
        return False


def make_handler(api: Api, page: str, port: int):
    host_ok = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # keep the console quiet
            pass

        def _ok(self) -> bool:
            return self.headers.get("Host", "") in host_ok  # blocks DNS-rebinding tricks

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if not self._ok():
                return self._send(403, b"forbidden", "text/plain")
            if u.path in ("/style.css", "/app.js"):
                ctype = "text/css" if u.path.endswith(".css") else "text/javascript"
                return self._send(200, (WEB / u.path[1:]).read_bytes(), ctype + "; charset=utf-8")
            if u.path in ("/", "/ui.html"):
                if urllib.parse.parse_qs(u.query).get("k", [""])[0] != api._token:
                    return self._send(403, b"forbidden", "text/plain")
                icon = f'<link rel="icon" href="data:image/png;base64,{LOGO_PNG}">'
                html = page.replace("</head>", f'{icon}<script>window.__FLOW__={json.dumps(api._token)};</script></head>', 1)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if u.path == "/events":
                if urllib.parse.parse_qs(u.query).get("t", [""])[0] != api._token:
                    return self._send(403, b"forbidden", "text/plain")
                q: queue.Queue = queue.Queue()
                with api._clients_lock:
                    api._clients.append(q)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(b": hi\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=10)
                            self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                        except queue.Empty:
                            self.wfile.write(b": hb\n\n")
                        self.wfile.flush()
                except (OSError, ValueError):
                    pass
                finally:
                    with api._clients_lock:
                        if q in api._clients:
                            api._clients.remove(q)
                    self.close_connection = True
                return
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            if not self._ok() or self.headers.get("X-Token") != api._token:
                return self._send(403, b"forbidden", "text/plain")
            n = int(self.headers.get("Content-Length") or 0)
            try:
                if u.path == "/upload":  # a file dropped on the Converter
                    raw = Path(urllib.parse.parse_qs(u.query).get("name", ["file"])[0])
                    ext = safe_name(raw.suffix, 10) if raw.suffix else ""
                    name = safe_name(raw.stem, 80) + (f".{ext.lstrip('.')}" if ext else "")
                    api._updir.mkdir(parents=True, exist_ok=True)
                    dest = Path(tempfile.mkdtemp(dir=api._updir)) / name
                    with open(dest, "wb") as f:
                        left = n
                        while left > 0:
                            chunk = self.rfile.read(min(1 << 20, left))
                            if not chunk:
                                break
                            f.write(chunk)
                            left -= len(chunk)
                    res = api.probe(str(dest))
                    if res:
                        res["name"] = name
                    return self._send(200, json.dumps(res).encode("utf-8"))
                if not u.path.startswith("/api/"):
                    return self._send(404, b"not found", "text/plain")
                name = u.path[5:]
                fn = getattr(api, name, None) if not name.startswith("_") else None
                if not callable(fn):
                    return self._send(404, b"unknown call", "text/plain")
                args = json.loads(self.rfile.read(n) or b"[]")
                return self._send(200, json.dumps(fn(*args)).encode("utf-8"))
            except Exception as e:  # noqa: BLE001
                api.log("ERROR", f"Internal error in {u.path}: {e}")
                return self._send(500, str(e).encode("utf-8"), "text/plain")

    return Handler


def main() -> None:
    if "--make-icon" in sys.argv:
        i = sys.argv.index("--make-icon")
        make_icon(sys.argv[i + 1] if len(sys.argv) > i + 1 else "icon.ico")
        return
    _enable_dpi_awareness()
    if _already_running():
        return
    try:
        import webview
    except ImportError:
        _fatal(APP_TITLE, "pywebview is not installed.\n\nRun:  pip install -r requirements.txt")
    api = Api()
    # A private connection between the window and the engine; it only listens on this PC.
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: None)  # port picked first, handler set next
    port = server.server_address[1]
    server.RequestHandlerClass = make_handler(api, (WEB / "index.html").read_text("utf-8"), port)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        config_dir().mkdir(parents=True, exist_ok=True)
        (config_dir() / "running").write_text(f"{port} {api._token}", "utf-8")
    except OSError:
        pass

    api._window = webview.create_window(APP_TITLE, f"http://127.0.0.1:{port}/?k={api._token}", width=1280, height=780,
                                        min_size=(900, 560), background_color="#07090E", text_select=True)
    api._window.events.shown += lambda: _paint_title_bar(api._window)
    api._window.events.shown += lambda: _let_windows_close(api._window)
    api._window.events.minimized += lambda: setattr(api, "_minimized", True)
    api._window.events.restored += lambda: setattr(api, "_minimized", False)
    tray = Tray(api, LOGO_PNG)
    if tray.start():
        api._tray = tray
    api._window.events.closing += api._close_requested
    try:
        # "edgechromium" stops Windows from silently falling back to the old Internet Explorer engine
        webview.start(gui="edgechromium" if os.name == "nt" else None)
    except Exception as e:  # noqa: BLE001
        _fatal(APP_TITLE, "The app window could not be created.\n\nOn Windows, install the free "
                          f"\"Microsoft Edge WebView2 Runtime\" and try again.\n\n{e}")
    tray.stop()
    api._on_closing()  # the window was closed
    os._exit(0)


def run() -> None:
    """Start the app; if anything goes wrong, show it and save it (a windowed .exe would otherwise just vanish)."""
    for name in ("stdout", "stderr"):  # a windowed exe has no console; keep libraries from choking on that
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    try:
        main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        import traceback
        tb = traceback.format_exc()
        where = ""
        try:
            d = config_dir()
            d.mkdir(parents=True, exist_ok=True)
            (d / "crash.log").write_text(tb, "utf-8")
            where = f"\n\nSaved to: {d / 'crash.log'}"
        except OSError:
            pass
        _fatal(APP_TITLE, "The app hit an error and had to close.\n\n" + tb[-1200:] + where)
