"""PROPOSED consent-policy texts for the owner (Master 4.2). DRAFT - NEEDS OWNER REVIEW - NOT APPROVED, and NOT reviewed by any legal/privacy expert.

Nothing here is active. An Admin can load a proposal as a DRAFT row (`POST /admin/training-data/consent-policies/from-proposal`); a draft becomes effective only when a real Admin approves it with the exact version,
the SHA-256 shown, a reason and a legal/privacy review reference. Approval is refused while a `[[..._REQUIRED]]` placeholder remains in the text (BLOCKED FOR ACTIVATION): the erasure-request channel has not been
supplied by the owner and must be filled in by editing the draft. Changing a word means a new draft (and a new hash); an approved text can never be edited.
"""

STUDENT_V2_VERSION = "2026-12-v2"   # SUPERSEDED PROPOSAL (kept for history): described a one-time account-level consent with AUTOMATIC submission, which the owner rejected in Round 14 (decision A)
STAFF_VERSION = "2026-12-v1"        # the staff text is unchanged
VERSION = STAFF_VERSION             # kept for older references
ERASURE_PLACEHOLDER = "[[ERASURE_CHANNEL_REQUIRED]]"

STUDENT_V2_TITLE = "Cho phép dùng các bản ghi âm Speaking của bạn để cải thiện AI (tùy chọn)"
STUDENT_V2_BODY = f"""CHÍNH SÁCH ĐỒNG Ý SỬ DỤNG BẢN GHI ÂM ĐỂ CẢI THIỆN AI - phiên bản {STUDENT_V2_VERSION}
Đây là sự đồng ý TÙY CHỌN, bạn chỉ cần chọn MỘT LẦN cho tài khoản của mình. Bạn luyện nói và nhận điểm như bình thường dù có đồng ý hay không.

1. Phạm vi đồng ý. Nếu bạn chọn "Đồng ý", sự đồng ý này áp dụng cho các bản ghi Speaking đủ điều kiện mà bạn tạo SAU khi chính sách này được phê duyệt và trong lúc sự đồng ý còn hiệu lực. Mỗi bản ghi đó, sau khi được chấm điểm, sẽ được hệ thống TỰ ĐỘNG gửi vào hàng chờ giáo viên review; bạn không cần xác nhận lại từng bản ghi. Bản ghi tạo trước khi chính sách được phê duyệt, hoặc mà hệ thống không xác minh được thời điểm ghi âm, không được gửi.
2. Mục đích. THLearn dùng các bản ghi này để huấn luyện và đánh giá hai loại mô hình AI của hệ thống: nhận dạng giọng nói (chuyển lời nói thành chữ) và chấm điểm Speaking. Không dùng cho quảng cáo và không bán.
3. Dữ liệu được dùng. Tệp âm thanh của bản ghi, bản chép lời (transcript) do hệ thống tạo, kết quả chấm của AI (gồm điểm khớp từ và điểm theo tiêu chí), chủ đề bài nói và câu mẫu, cùng các bản sửa transcript, nhãn và điểm của giáo viên. Không dùng họ tên, email, ảnh, tin nhắn chat hay dữ liệu học tập khác của bạn.
4. Âm thanh. Giáo viên được phân công sẽ nghe bản ghi để kiểm tra; quản trị viên có thể nghe khi duyệt. Giọng nói của bạn tự nó có thể giúp nhận ra bạn.
5. Transcript. Giáo viên có thể sửa transcript; bản đã sửa trở thành nhãn dùng để huấn luyện và đánh giá, còn bản gốc của hệ thống vẫn được giữ nguyên. Nếu bạn nói ra thông tin cá nhân, thông tin đó có thể nằm trong transcript.
6. Huấn luyện và đánh giá AI. Chỉ bản ghi đã được giáo viên review và quản trị viên phê duyệt mới có thể vào tập dữ liệu huấn luyện hoặc đánh giá (benchmark). Phê duyệt chưa có nghĩa là bản ghi đã được đưa vào tập dữ liệu. Một người nói chỉ nằm ở một phía: huấn luyện hoặc đánh giá.
7. Ai được truy cập. Chỉ giáo viên được phân công (mỗi lần nhận tối đa 48 giờ, sau đó mẫu tự trả về hàng chờ) và quản trị viên được phân quyền. Mọi lần nhận, trả, duyệt, từ chối đều được ghi lại và không sửa hoặc xóa được. Không chia sẻ cho bên thứ ba.
8. Quy trình giáo viên review. Giáo viên nghe bản ghi, sửa transcript và chấm điểm độc lập trước khi xem kết quả của AI, rồi nộp để quản trị viên quyết định.
9. Giới hạn của việc ẩn danh. Trong hàng chờ giáo viên và màn hình quản trị không hiện tên hay email của bạn, nhưng giọng nói và nội dung bài nói có thể giúp nhận ra bạn. Chúng tôi không thể đảm bảo ẩn danh tuyệt đối.
10. Thời hạn lưu giữ. Tối đa 24 tháng kể từ ngày ghi âm. Hết thời hạn, tệp âm thanh bị xóa khỏi hệ thống và bản ghi không còn được dùng. Hồ sơ kiểm toán bất biến (thời điểm đồng ý hoặc rút, phiên bản và mã băm chính sách, bản chép lời, điểm và nhãn gắn với bản ghi, không kèm âm thanh) vẫn được giữ và không được đưa vào tập dữ liệu mới.
11. Yêu cầu xóa. Bạn có thể yêu cầu xóa bản ghi và dữ liệu liên quan qua {ERASURE_PLACEHOLDER}. Mục tiêu xử lý: trong vòng 30 ngày.
12. Rút đồng ý. Bất cứ lúc nào, ở trang "Sử dụng bản ghi để cải thiện AI" trong phần cài đặt. Rút đồng ý có hiệu lực ngay: (a) hệ thống ngừng gửi các bản ghi tương lai; (b) mọi bản ghi đã gửi trước đó bị rút khỏi việc review và huấn luyện về sau, kể cả bản đang chờ hoặc đang được giáo viên nhận review, và quản trị viên không phê duyệt hay đưa chúng vào tập dữ liệu mới được nữa; (c) giáo viên và quản trị viên không nghe lại được các bản ghi đó. Nếu bạn muốn đồng ý lại sau này, việc đó chỉ áp dụng cho các bản ghi bạn tạo sau lần đồng ý mới.
13. Mô hình và tập dữ liệu đã có. Tập dữ liệu đã chốt có chứa bản ghi của bạn trước khi bạn rút đồng ý sẽ được thay bằng một phiên bản không chứa bản ghi đó trước lần huấn luyện kế tiếp. Chúng tôi KHÔNG cam kết xóa ảnh hưởng của bản ghi khỏi các mô hình đã được huấn luyện trước đó.
14. Không đồng ý. Nếu bạn chọn "Không, cảm ơn" hoặc bỏ qua, việc luyện tập, điểm số và lịch sử của bạn không bị ảnh hưởng, và không có bản ghi nào của bạn được gửi.
15. Phiên bản và xác nhận lại. Chính sách có số phiên bản. Khi có phiên bản mới, sự đồng ý theo phiên bản cũ không còn hiệu lực cho các bản ghi tạo sau đó và bạn phải xác nhận lại. Hệ thống lưu thời điểm, phiên bản và mã băm của đúng nội dung bạn đã thấy.
16. Độ tuổi. Chỉ tài khoản đã được xác nhận là người trưởng thành mới có thể đồng ý. Hiện chưa hỗ trợ người dưới 18 tuổi và chưa có quy trình người giám hộ.
17. Bên ngoài. Bản ghi và dữ liệu huấn luyện phát sinh từ chúng không được trao cho đối tác hoặc nhà cung cấp bên ngoài để huấn luyện bên ngoài hệ thống.
18. Bản ghi của giáo viên. Bản ghi của giáo viên thuộc các nhiệm vụ huấn luyện được xử lý theo một chính sách riêng với sự đồng ý riêng của giáo viên; sự đồng ý của học viên không được dùng cho việc đó.
19. Điều kiện để một bản ghi vào tập dữ liệu. Một bản ghi chỉ vào tập dữ liệu khi: sự đồng ý hiện hành của bạn còn hiệu lực với đúng phiên bản chính sách này, tài khoản đã được xác nhận trưởng thành, hệ thống xác minh được bản ghi được tạo SAU thời điểm chính sách này được phê duyệt, giáo viên đã review, quản trị viên đã phê duyệt và bản ghi không nằm trong danh sách loại trừ. Các điều kiện này được kiểm tra lại ngay khi đưa vào tập dữ liệu.
"""

# ---- Round 14 (owner decisions A-D): the CURRENT student proposal. DRAFT - OWNER/LEGAL REVIEW REQUIRED. Matches the implemented workflow: an EXPLICIT consent for ONE recording, for the purpose
# "Teacher Review" only; AI training is a SEPARATE purpose (the account-level "AI training" consent) and needs two independent Teacher reviews and an Admin approval on top. Automatic submission is OFF.
# Three required placeholders keep the text BLOCKED FOR ACTIVATION until the owner/legal reviewer replaces them (a text change = a new draft and a new hash): the legal-review/approval line,
# the effective date and the contact / erasure channel. Nothing here claims legal compliance.
LEGAL_PLACEHOLDER = "[[OWNER_LEGAL_APPROVAL_REQUIRED]]"
EFFECTIVE_DATE_PLACEHOLDER = "[[EFFECTIVE_DATE_REQUIRED]]"
CONTACT_PLACEHOLDER = "[[OWNER_CONTACT_AND_ERASURE_CHANNEL_REQUIRED]]"
STUDENT_VERSION = "2026-12-v3"
STUDENT_TITLE = "Gửi một bản ghi Speaking cho giáo viên review (tùy chọn, cho từng bản ghi)"
STUDENT_BODY = f"""CHÍNH SÁCH ĐỒNG Ý GỬI BẢN GHI CHO GIÁO VIÊN REVIEW - phiên bản {STUDENT_VERSION}
Trạng thái: BẢN NHÁP - CẦN CHỦ DỰ ÁN VÀ BỘ PHẬN PHÁP LÝ XEM XÉT. {LEGAL_PLACEHOLDER}
Ngày hiệu lực: {EFFECTIVE_DATE_PLACEHOLDER}

1. Ba mục đích khác nhau. (a) Xử lý để cung cấp dịch vụ: hệ thống xử lý bản ghi âm của bạn để chấm điểm Speaking Practice bằng AI và lưu lịch sử luyện tập (theo điều khoản xử lý dữ liệu bạn đã đồng ý khi đăng nhập). (b) Review của giáo viên: chính sách này chỉ hỏi bạn có muốn gửi MỘT bản ghi cụ thể cho giáo viên review hay không. (c) Huấn luyện AI: là một mục đích riêng, cần sự đồng ý "huấn luyện AI" riêng của bạn. Đồng ý cho giáo viên review KHÔNG có nghĩa là đồng ý cho huấn luyện AI, và đồng ý huấn luyện AI KHÔNG tự động gửi bản ghi nào cho giáo viên.
2. Phạm vi. Mỗi lần đồng ý chỉ áp dụng cho ĐÚNG MỘT bản ghi mà bạn chọn trên trang kết quả, bằng cách tự đánh dấu ô xác nhận (ô này không bao giờ được đánh dấu sẵn) và bấm "Gửi cho giáo viên review". Hệ thống không tự gửi bản ghi nào, không suy ra sự đồng ý từ việc bạn đăng nhập hoặc hoàn thành bài luyện nói, và không ai khác (giáo viên, quản trị viên, hệ thống) có thể đồng ý thay bạn.
3. Điều kiện để một bản ghi có thể được gửi. Bản ghi phải được thu theo phiên có kiểm tra tính toàn vẹn (máy chủ xác nhận thời điểm thu âm), được tạo SAU thời điểm chính sách này được phê duyệt (hệ thống so sánh với thời điểm thu âm do máy chủ xác nhận, không dùng thời điểm nộp bài), đã được AI chấm xong, và tài khoản của bạn phải đáp ứng điều kiện độ tuổi theo mục 13. Nếu bản ghi không đủ điều kiện, trang kết quả cho bạn biết lý do và không gửi gì.
4. Dữ liệu giáo viên được xem. Tệp âm thanh của bản ghi, bản chép lời do hệ thống tạo, chủ đề và câu mẫu (nếu bài luyện có câu mẫu), trạng thái kiểm tra tính toàn vẹn khi thu âm. Kết quả chấm của AI chỉ hiện cho giáo viên SAU khi giáo viên đã tự chấm độc lập. Giáo viên không thấy họ tên, email hay dữ liệu học tập khác của bạn; bản ghi được hiển thị dưới một mã. Giọng nói và nội dung bài nói vẫn có thể giúp nhận ra bạn, nên chúng tôi không thể đảm bảo ẩn danh tuyệt đối.
5. Danh tính người nói không được xác minh. Hệ thống kiểm tra rằng bản ghi được thu trực tiếp trong một phiên do máy chủ mở, nhưng KHÔNG xác minh người đang nói có đúng là bạn hay không. Giáo viên và quản trị viên thấy rõ điều này.
6. Mục đích của review. Giáo viên nghe bản ghi, sửa bản chép lời và chấm theo bốn tiêu chí của hệ thống (nội dung, ngữ pháp, từ vựng, độ trôi chảy). Review không thay đổi điểm Speaking Practice bạn đã nhận.
7. Ai được truy cập. Chỉ giáo viên được phân công (mỗi lần nhận tối đa 48 giờ, sau đó bản ghi trở về hàng chờ) và quản trị viên được phân quyền. Mọi lần nhận, trả, review, phân xử, phê duyệt và từ chối đều được ghi lại và không sửa hoặc xóa được. Không chia sẻ cho bên thứ ba và không trao cho đối tác hoặc nhà cung cấp bên ngoài.
8. Hai giáo viên độc lập và phân xử. Nếu bản ghi được xem xét làm dữ liệu chuẩn cho huấn luyện AI, hai giáo viên khác nhau review độc lập, không thấy kết quả của nhau. Nếu hai kết quả khác nhau quá mức cho phép (theo tiêu chí do chủ dự án phê duyệt), một giáo viên thứ ba phân xử và ghi lý do. Kết quả review của giáo viên chưa phải là phê duyệt dữ liệu.
9. Quản trị viên. Quản trị viên quyết định cuối cùng bản ghi có được đưa vào tập dữ liệu hay không và phải ghi lý do. Không có việc huấn luyện AI nào tự động bắt đầu.
10. Huấn luyện AI. Một bản ghi chỉ có thể vào tập dữ liệu huấn luyện hoặc đánh giá khi: sự đồng ý gửi review cho bản ghi đó còn hiệu lực theo đúng phiên bản chính sách này; sự đồng ý "huấn luyện AI" riêng của bạn còn hiệu lực; hai giáo viên đã review độc lập (và đã phân xử nếu cần); quản trị viên đã phê duyệt; và bản ghi không nằm trong danh sách loại trừ. Các điều kiện này được kiểm tra lại ngay khi đưa vào tập dữ liệu.
11. Thời hạn lưu giữ. Tối đa 24 tháng kể từ ngày ghi âm (thời hạn này cần chủ dự án phê duyệt). Hết thời hạn, tệp âm thanh bị xóa. Hồ sơ kiểm toán bất biến (thời điểm đồng ý hoặc rút, phiên bản và mã băm chính sách, bản chép lời, điểm và nhãn, không kèm âm thanh) vẫn được giữ và không được đưa vào tập dữ liệu mới.
12. Rút đồng ý. Bất cứ lúc nào, ở trang "Sử dụng bản ghi để cải thiện AI". (a) Rút đồng ý gửi review cho một bản ghi: bản ghi rời khỏi hàng chờ giáo viên, không thể được phê duyệt hay đưa vào tập dữ liệu mới, và tập dữ liệu đã chốt có chứa nó sẽ được thay bằng một phiên bản không chứa nó trước lần huấn luyện kế tiếp. Việc rút là cuối cùng cho bản ghi đó. (b) Rút đồng ý huấn luyện AI: không bản ghi nào của bạn được đưa vào tập dữ liệu huấn luyện mới, và tập dữ liệu đã chốt có chứa bản ghi của bạn sẽ được đánh dấu để thay thế; việc review của giáo viên cho bản ghi bạn đã gửi không bị ảnh hưởng trừ khi bạn rút cả đồng ý theo (a). Chúng tôi KHÔNG cam kết xóa ảnh hưởng của bản ghi khỏi các mô hình đã được huấn luyện trước đó.
13. Độ tuổi. Chỉ tài khoản đã được quản trị viên xác nhận là người trưởng thành theo quy trình được chủ dự án phê duyệt mới có thể gửi bản ghi. Hiện chưa hỗ trợ người dưới 18 tuổi và chưa có quy trình người giám hộ.
14. Không đồng ý. Nếu bạn không đánh dấu ô xác nhận, chọn "Không, cảm ơn" hoặc bỏ qua, việc luyện tập, điểm số và lịch sử của bạn không bị ảnh hưởng và không có gì được gửi.
15. Phiên bản và xác nhận lại. Chính sách có số phiên bản và mã băm của đúng nội dung bạn thấy; hệ thống lưu thời điểm, phiên bản và mã băm khi bạn đồng ý. Khi có phiên bản mới, sự đồng ý theo phiên bản cũ không còn hiệu lực và bản ghi chỉ được gửi lại khi bạn đồng ý lại.
16. Quyền của bạn. Bạn có quyền xem lịch sử đồng ý của từng bản ghi, rút đồng ý, yêu cầu xóa bản ghi và dữ liệu liên quan, và đặt câu hỏi về việc xử lý dữ liệu. Liên hệ và yêu cầu xóa: {CONTACT_PLACEHOLDER}. Thời hạn xử lý mục tiêu: [chủ dự án xác định].
17. Bản ghi của giáo viên. Bản ghi của giáo viên trong các nhiệm vụ huấn luyện theo một chính sách riêng với sự đồng ý riêng; sự đồng ý của học viên không được dùng cho việc đó.
"""

STAFF_TITLE = "Sử dụng bản ghi âm nhiệm vụ huấn luyện của giáo viên (tùy chọn)"
STAFF_BODY = f"""CHÍNH SÁCH ĐỒNG Ý CỦA GIÁO VIÊN CHO BẢN GHI NHIỆM VỤ HUẤN LUYỆN AI - phiên bản {STAFF_VERSION}
Văn bản này chỉ áp dụng cho các bản ghi bạn thực hiện trong nhiệm vụ ghi âm do quản trị viên giao. Sự đồng ý của học viên không thay thế sự đồng ý này, và việc dùng chấm điểm AI cho công việc của bạn không có nghĩa là bạn đồng ý cho huấn luyện.

1. Mục đích. Dùng các bản ghi nhiệm vụ của bạn để huấn luyện và đánh giá mô hình nhận dạng giọng nói, chấm điểm Speaking, phát âm hoặc đánh giá hội thoại của THLearn. Không dùng cho quảng cáo, không bán, không trao cho bên ngoài để huấn luyện bên ngoài hệ thống.
2. Dữ liệu. Tệp âm thanh của bản ghi, transcript, kết quả AI (nếu có), nội dung nhiệm vụ và các bản sửa hoặc điểm của người review.
3. Ai được truy cập. Quản trị viên và người review được phân quyền. Mọi truy cập và quyết định được ghi lại và không sửa hoặc xóa được. Giọng nói của bạn tự nó có thể giúp nhận ra bạn.
4. Review và dataset. Bản ghi chỉ vào tập dữ liệu sau khi được review và quản trị viên phê duyệt, và chỉ khi sự đồng ý này còn hiệu lực.
5. Thời hạn lưu giữ. Tối đa 24 tháng kể từ ngày ghi âm; hết hạn thì tệp âm thanh bị xóa. Hồ sơ kiểm toán bất biến không kèm âm thanh vẫn được giữ.
6. Rút đồng ý. Bất cứ lúc nào. Từ đó bạn không thể nộp bản ghi nhiệm vụ mới, và các bản ghi cũ của bạn không được thêm vào tập dữ liệu mới; tập dữ liệu đã chốt có chứa chúng sẽ được thay thế trước lần huấn luyện kế tiếp. Mô hình đã huấn luyện trước đó không được cam kết xóa ảnh hưởng.
7. Yêu cầu xóa. Qua {ERASURE_PLACEHOLDER}; mục tiêu xử lý trong vòng 30 ngày.
8. Từ chối. Bạn chọn "Không, cảm ơn" thì không thể nộp bản ghi cho nhiệm vụ huấn luyện, nhưng quyền sử dụng các chức năng còn lại không bị ảnh hưởng.
9. Phiên bản. Khi có phiên bản mới, sự đồng ý cũ không còn hiệu lực và phải xác nhận lại. Hệ thống lưu thời điểm, phiên bản và mã băm của nội dung bạn đã thấy.
"""

PROPOSALS: dict[tuple[str, str], tuple[str, str]] = {
    ("student", STUDENT_V2_VERSION): (STUDENT_V2_TITLE, STUDENT_V2_BODY),
    ("student", STUDENT_VERSION): (STUDENT_TITLE, STUDENT_BODY),
    ("staff", STAFF_VERSION): (STAFF_TITLE, STAFF_BODY),
}
